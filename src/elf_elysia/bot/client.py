"""Discord の受信・送信とスラッシュコマンド。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Literal

import aiohttp
import discord
from discord import app_commands

from elf_elysia import updater
from elf_elysia.bot import command_names as names
from elf_elysia.bot.attention import (
    BOT_NOTE,
    JUDGE_INSTRUCTION,
    MAX_BOT_TURNS,
    Line,
    Room,
    called_by_name,
    heard_block,
    wants_to_join,
)
from elf_elysia.bot.confirm import ConfirmView
from elf_elysia.bot.content import (
    AttachmentInfo,
    build_header,
    decide_attachment,
    to_media_part,
)
from elf_elysia.bot.memory_view import MemoryView, list_text
from elf_elysia.bot.voice import VoiceManager
from elf_elysia.config import Settings
from elf_elysia.engine import (
    BudgetExceeded,
    ChatEngine,
    is_overloaded,
    is_payment_required,
    is_rate_limited,
)
from elf_elysia.persona import PersonaStore
from elf_elysia.text import normalize_for_tts, split_message, strip_bot_mention
from elf_elysia.tts.client import TTSClient, TTSUnavailable

log = logging.getLogger(__name__)

# 残高の表示を計算し直す間隔（秒）。返事のたびにも計算し、表示が変わるときだけ Discord に送る
STATUS_INTERVAL = 60

BUDGET_MESSAGE = (
    "ごめんなさい、今日はおしゃべりの上限に達しちゃったみたい。また明日、続きを聞かせてね♪"
)
MONTHLY_BUDGET_MESSAGE = "ごめんなさい、今月のおしゃべりの分はもう使い切っちゃったみたい。来月また、たくさんお話ししましょ♪"
BUSY_MESSAGE = "いま向こう側がとっても混んでるみたい。少し時間をおいて、もう一度話しかけてくれる？"
RATE_LIMIT_MESSAGE = (
    "ちょっとおしゃべりしすぎちゃったみたい。1分くらい休んでから、また話しかけてね♪"
)
RESET_QUESTION = (
    "ここでのお話を全部忘れて、最初からやり直すの？ 一度忘れたら、もう思い出せないわよ。"
)
RESET_WORKING = "わかったわ。いま忘れているところよ……"
RESET_DONE = "新しくお話ししましょ♪"
RESET_CANCELLED = "よかった。ここでのお話は、ちゃんと覚えているわ。"
RESET_EXPIRED = "返事がなかったから、何も忘れていないわ。"
NO_MEMORY_MESSAGE = (
    "まだ何も覚えていないわ。「覚えておいて」と言ってくれたことと、お話の中で長く役立ちそうなことを、"
    "お話が終わって10分くらいしたら覚えておくわね。"
)
MEMORY_OFF_MESSAGE = "いまは、長く覚えておく機能を使っていないの。"
MUTE_MESSAGE = (
    "わかったわ。静かにしてるわね。また話したくなったら、`/elf unmute` で呼んでちょうだい。"
)
UNMUTE_MESSAGE = "やっとお話しできるわ！ 何の話から始めましょうか。"
ERROR_MESSAGE = "あら…ちょっと調子が悪いみたい。少し時間をおいて、もう一度話しかけてくれる？"


def conversation_key(message: discord.Message) -> str:
    if message.guild is None:
        return f"dm-{message.author.id}"
    return f"ch-{message.channel.id}"


class ElfBot(discord.Client):
    def __init__(
        self,
        settings: Settings,
        engine: ChatEngine,
        persona: PersonaStore,
        tts: TTSClient | None,
    ):
        intents = discord.Intents.default()
        intents.message_content = True  # Developer Portal でも有効化が必要
        intents.voice_states = True
        super().__init__(intents=intents)
        self.settings = settings
        self.engine = engine
        self.persona = persona
        self.tts = tts
        self.voice = VoiceManager()
        self.tree = app_commands.CommandTree(self)
        self.update_lock = asyncio.Lock()  # /update を同時に2つ動かさない
        self.restart_requested = False  # /update で更新したら、終了後に起動し直す
        self.muted = settings.mute_file.exists()  # /elf mute の間は、どこでも返事をしない
        self.rooms: dict[int, Room] = {}  # 会話用のチャンネルで聞いた、最近の発言
        self.dashboard: Any = None
        self._status_text: str | None = None
        self._status_task: asyncio.Task[None] | None = None
        self._register_commands()

    # ------------------------------------------------------------------ 起動
    async def setup_hook(self) -> None:
        self.engine.start()
        if self.settings.dashboard_port:
            from elf_elysia.web.dashboard import Dashboard

            self.dashboard = Dashboard(self)
            try:
                await self.dashboard.start()
            except OSError:
                # ポートが使われているなどで開けなくても、bot 本体は動かし続ける
                log.exception("ダッシュボードを起動できなかった")
                self.dashboard = None
        if self.settings.guilds:
            for gid in self.settings.guilds:
                guild = discord.Object(id=gid)
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()

    async def on_ready(self) -> None:
        log.info("ログインした: %s (id=%s)", self.user, self.user.id if self.user else "?")
        self._status_text = None  # 接続し直すとステータスは消えるので、必ず出し直す
        await self.update_status()
        if self._status_task is None:
            self._status_task = asyncio.create_task(self._status_loop())
        # /update で再起動したなら、/update を打った本人にだけ戻ってきたことを知らせる
        note = updater.pop_restart_note(self.settings.restart_note)
        if note:
            await self._announce_back(note)

    async def update_status(self) -> None:
        """ステータス欄に、今月の上限から推定費用を引いた残りを出す。変わったときだけ更新する。"""
        limit = self.settings.monthly_budget_usd
        if limit <= 0:
            return
        try:
            left = self.engine.usage.month_remaining(limit)
            text = f"Balance: ${left:.2f}"
            if text == self._status_text:
                return
            await self.change_presence(activity=discord.CustomActivity(name=text))
            self._status_text = text
            log.info("ステータスを更新した: %s", text)
        except Exception:  # 表示だけの機能なので、失敗しても会話は続ける
            log.warning("ステータスを更新できなかった", exc_info=True)

    async def _status_loop(self) -> None:
        while True:
            await asyncio.sleep(STATUS_INTERVAL)
            await self.update_status()

    async def _announce_back(self, note: dict) -> None:
        """/update の interaction のトークン（15分有効）で、本人にだけ見える返事を送る。"""
        took = max(0, int(time.time()) - int(note.get("at", 0)))
        if note.get("old") and note.get("new") and note["old"] != note["new"]:
            text = f"ただいま、艦長♪ `{note['old']}` → `{note['new']}` で動いてるわ（再起動に{took}秒）"
        else:
            text = f"再起動して戻ってきたわ（{took}秒）"
        app_id, token = note.get("application_id"), note.get("token")
        if not (app_id and token):
            return
        url = f"https://discord.com/api/v10/webhooks/{int(app_id)}/{token}"
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            # flags=64 は「本人にだけ見える」
            async with (
                aiohttp.ClientSession(timeout=timeout) as s,
                s.post(url, json={"content": text, "flags": 64}) as r,
            ):
                if r.status >= 300:
                    log.warning("再起動の知らせを送れなかった: HTTP %s", r.status)
        except (aiohttp.ClientError, TimeoutError):
            log.exception("再起動の知らせを送れなかった")

    async def close(self) -> None:
        if self._status_task is not None:
            self._status_task.cancel()
            self._status_task = None
        if self.dashboard is not None:
            await self.dashboard.stop()
            self.dashboard = None
        await self.voice.close()
        await self.engine.close()
        await super().close()

    # ------------------------------------------------------------------ 権限
    async def is_admin(self, user: discord.abc.User) -> bool:
        """/update を使える人: ELF_ADMIN_USER_IDS の人と、Discord のアプリの持ち主（チームならそのメンバー）。"""
        if user.id in self.settings.admin_users:
            return True
        app = await self.application_info()
        if app.team:
            return any(m.id == user.id for m in app.team.members)
        return app.owner.id == user.id

    def _is_allowed(self, user: discord.abc.User) -> bool:
        allowed = self.settings.allowed_users
        return not allowed or user.id in allowed

    def _self_role_id(self, message: discord.Message) -> int | None:
        """招待時に自動で作られる bot 用のロール（bot と同じ名前）の ID。"""
        guild = message.guild
        role = getattr(guild, "self_role", None) if guild is not None else None
        return role.id if role is not None else None

    def _mentions_me(self, message: discord.Message) -> bool:
        if self.user in message.mentions:
            return True
        # 入力欄の候補から同名のロールを選ぶと、bot 本人ではなくロールへのメンションになる
        role_id = self._self_role_id(message)
        return role_id is not None and any(
            r.id == role_id for r in getattr(message, "role_mentions", [])
        )

    def _route(self, message: discord.Message) -> Literal["reply", "judge", "ignore"]:
        """reply: 必ず返事をする / judge: 会話の流れを見て決める / ignore: 返事をしない。"""
        if self.user is None or message.author.id == self.user.id:
            return "ignore"
        if not self._in_allowed_place(message):
            log.debug("会話できる場所ではないため無視した (channel=%s)", message.channel.id)
            return "ignore"
        if message.author.bot:
            # ほかの bot には、会話用のチャンネルでメンションされたときだけ返事をする
            if self._in_talk_channel(message) and self._mentions_me(message):
                if self._room(message).bot_turns < MAX_BOT_TURNS:
                    return "reply"
                log.info("bot への返事が続いたため、人が話すまで休む")
            return "ignore"
        if not self._is_allowed(message.author):
            log.info(
                "許可されていないユーザーの発言を無視した (user_id=%s)。ELF_ALLOWED_USER_IDS を確認する",
                message.author.id,
            )
            return "ignore"
        if message.guild is None or self._mentions_me(message):
            return "reply"
        ref = message.reference
        replied = ref.resolved if ref and isinstance(ref.resolved, discord.Message) else None
        if replied is not None and replied.author.id == self.user.id:
            return "reply"
        if self._in_talk_channel(message):
            # 会話用のチャンネルでも、他の人（Oniya などの bot を含む）に向けた発言には割り込まない
            if replied is not None or any(m.id != self.user.id for m in message.mentions):
                log.debug("他の人に向けた発言のため無視した (channel=%s)", message.channel.id)
                return "ignore"
            if not self.settings.join_by_context or called_by_name(message.content):
                return "reply"
            return "judge"
        log.debug("メンションも返信も無いため無視した (channel=%s)", message.channel.id)
        return "ignore"

    def _room(self, message: discord.Message) -> Room:
        return self.rooms.setdefault(message.channel.id, Room())

    def _hear(self, message: discord.Message) -> Line | None:
        """会話用のチャンネルの発言を覚える。許可されていない人の発言は覚えない。"""
        if self.user is None or not self._in_talk_channel(message):
            return None
        author = message.author
        is_me = author.id == self.user.id
        if not (is_me or author.bot or self._is_allowed(author)):
            return None
        room = self._room(message)
        if not author.bot and not is_me:
            room.bot_turns = 0
        # clean_content は、メンションを ID ではなく名前で表した本文
        words = [getattr(message, "clean_content", None) or message.content]
        words += [f"[添付: {a.filename}]" for a in message.attachments]
        text = " ".join(w for w in words if w)
        if not text:
            return None
        return room.hear(author.display_name, text, is_bot=author.bot, is_me=is_me)

    async def _decide_to_join(self, message: discord.Message, line: Line | None) -> bool:
        """会話の流れをモデルに見せて、参加するかを決める。決められなければ黙っている。"""
        if line is None:
            return False
        try:
            answer = await self.engine.judge(
                JUDGE_INSTRUCTION, self._room(message).judge_body(line)
            )
        except Exception as e:
            log.warning("参加するかの判定に失敗したため、返事をしない（%s）", type(e).__name__)
            return False
        join = True if answer is None else wants_to_join(answer)
        log.info(
            "会話の流れから%s (channel=%s)",
            "参加する" if join else "見守る",
            message.channel.id,
        )
        return join

    def _in_allowed_place(self, message: discord.Message) -> bool:
        """ELF_ONLY_CHANNEL_IDS を設定していれば、その ID のチャンネルかスレッドだけで会話する。"""
        only = self.settings.only_channels
        return not only or message.channel.id in only

    def _in_talk_channel(self, message: discord.Message) -> bool:
        """ELF_CHANNEL_IDS のチャンネルか、その中のスレッド。場所を限定しているときは、その場所。"""
        if self.settings.only_channels:
            return self._in_allowed_place(message)
        talk = self.settings.talk_channels
        if message.channel.id in talk:
            return True
        parent_id = getattr(message.channel, "parent_id", None)
        return parent_id is not None and parent_id in talk

    # ------------------------------------------------------------------ 更新
    async def handle_update(self, interaction: discord.Interaction) -> None:
        if not await self.is_admin(interaction.user):
            await interaction.response.send_message(
                "このコマンドは bot の管理者だけが使えるの。", ephemeral=True
            )
            return
        if self.update_lock.locked():
            await interaction.response.send_message(
                "いま更新中よ。終わるまで待っててね。", ephemeral=True
            )
            return
        async with self.update_lock:
            await interaction.response.send_message(
                "GitHub から最新のコードを取ってくるわね…（Pi 3 だと数分かかることがあるの）",
                ephemeral=True,
            )
            result = await updater.update()
            lines = [f"**{result.message}**"]
            if result.changed:
                lines.append(f"`{result.old}` → `{result.new}`")
                lines += [f"- {c}" for c in result.commits[:15]]
                if len(result.commits) > 15:
                    lines.append(f"…ほか {len(result.commits) - 15} 件")
            if result.output:
                lines.append(f"```\n{result.output}\n```")
            restarting = result.ok and result.changed
            if restarting:
                lines.append("再起動するわ。戻ったら、ここ（あなたにだけ見える返事）で知らせるね。")
            log.info(
                "/update by %s: %s %s→%s", interaction.user, result.message, result.old, result.new
            )
            for chunk in split_message("\n".join(lines)):
                await interaction.followup.send(chunk, ephemeral=True)
            if restarting:
                # 戻ってきたら本人にだけ知らせるため、interaction のトークン（15分有効）を残す
                updater.save_restart_note(
                    self.settings.restart_note,
                    application_id=interaction.application_id,
                    token=interaction.token,
                    old=result.old,
                    new=result.new or result.old,
                )
                self.restart_requested = True
                await self.close()

    # ------------------------------------------------------------------ 黙る・再開する
    def set_muted(self, muted: bool) -> None:
        """黙る・再開するを切り替える。ファイルにも残し、再起動しても続くようにする。"""
        self.muted = muted
        if muted:
            self.settings.mute_file.parent.mkdir(parents=True, exist_ok=True)
            self.settings.mute_file.touch()
            self.voice.silence()
        else:
            self.settings.mute_file.unlink(missing_ok=True)

    async def _reply(self, message: discord.Message, text: str) -> None:
        # 返事を作っている間に /elf mute されたら、できあがった返事も送らない
        if not self.muted:
            await message.reply(text, mention_author=False)

    # ------------------------------------------------------------------ 受信
    async def on_message(self, message: discord.Message) -> None:
        # 黙っている間の発言は、覚えず、判定にも送らない
        line = None if self.muted else self._hear(message)
        route = self._route(message)
        if route == "ignore":
            return
        if self.muted:
            log.info("/elf mute で黙っているため、返事をしない (channel=%s)", message.channel.id)
            return
        if route == "judge" and not await self._decide_to_join(message, line):
            return
        if self.muted:  # 判定している間に /elf mute された
            return
        assert self.user is not None
        text = strip_bot_mention(message.content, self.user.id, self._self_role_id(message))
        content, notes = await self._collect_attachments(message)
        if not text and not content:
            if notes:
                await self._reply(message, "、".join(notes) + "みたい。")
            return

        is_voice = message.flags.voice
        name = message.author.display_name
        address = name if message.author.bot else self.persona.address_for(message.author.id)
        header = build_header(name, address, is_voice, notes)
        if message.author.bot:
            self._room(message).bot_turns += 1
            header += "\n" + BOT_NOTE
        heard = [x for x in self._room(message).before(line) if not x.told] if line else []
        if heard:
            header += "\n" + heard_block(heard)
        quoted = self._quoted_text(message)
        body = header + (f"\n[返信先の発言: {quoted}]" if quoted else "") + "\n" + (text or "")
        parts: list[Any] = [body.strip(), *content]

        key = conversation_key(message)
        try:
            async with message.channel.typing():
                # ほかの bot の発言は、長期記憶に使わない
                user_id = None if message.author.bot else message.author.id
                reply = await self.engine.reply(key, parts, user_id=user_id, said=text)
        except BudgetExceeded as e:
            text = MONTHLY_BUDGET_MESSAGE if e.period == "month" else BUDGET_MESSAGE
            await self._reply(message, text)
            return
        except Exception as e:
            log.exception("応答の生成に失敗した (key=%s)", key)
            if is_payment_required(e):
                text = MONTHLY_BUDGET_MESSAGE
            elif is_rate_limited(e):
                text = RATE_LIMIT_MESSAGE
            elif is_overloaded(e):
                text = BUSY_MESSAGE
            else:
                text = ERROR_MESSAGE
            await self._reply(message, text)
            return

        for x in [*heard, line] if line else []:
            x.told = True
        if not reply.text:
            reply.text = "……ふふっ、なんて言おうか迷っちゃった。もう一度聞かせて？"
        for i, chunk in enumerate(split_message(reply.text)):
            if i == 0:
                await self._reply(message, chunk)
            elif not self.muted:
                await message.channel.send(chunk)
        log.info(
            "応答した key=%s 入力=%d(キャッシュ%d) 出力=%d 検索=%d 推定$%.4f",
            key,
            reply.prompt_tokens,
            reply.cached_tokens,
            reply.output_tokens,
            reply.searches,
            reply.estimated_usd,
        )
        await self.update_status()

        if message.guild is not None:
            gv = self.voice.get(message.guild.id)
            if gv and gv.auto_speak:
                asyncio.create_task(self._speak(message.guild.id, reply.text))

    def _quoted_text(self, message: discord.Message) -> str | None:
        ref = message.reference
        if ref and isinstance(ref.resolved, discord.Message) and ref.resolved.content:
            # 改行を詰めて1行にする（見出しの行として扱い、思考の量の判定に数えないため）
            return " ".join(ref.resolved.content.split())[:300]
        return None

    async def _collect_attachments(self, message: discord.Message) -> tuple[list[Any], list[str]]:
        content: list[Any] = []
        notes: list[str] = []
        max_bytes = int(self.settings.max_attachment_mb * 1024 * 1024)
        for att in message.attachments[: self.settings.max_attachments]:
            info = AttachmentInfo(
                filename=att.filename,
                content_type=att.content_type,
                size=att.size,
                is_voice_message=message.flags.voice,
            )
            decision = decide_attachment(info, max_bytes, self.settings.backend)
            if not decision.accepted:
                notes.append(decision.reason or f"{att.filename} は読めない")
                continue
            try:
                data = await att.read()
            except discord.HTTPException:
                notes.append(f"{att.filename} の取得に失敗した")
                continue
            assert decision.mime_type is not None
            content.append(to_media_part(data, decision.mime_type, att.filename))
        if len(message.attachments) > self.settings.max_attachments:
            notes.append(f"添付は先頭の{self.settings.max_attachments}件だけ読んだ")
        return content, notes

    # ------------------------------------------------------------------ 音声
    async def _speak(self, guild_id: int, text: str) -> None:
        if self.tts is None or self.muted:
            return
        line = normalize_for_tts(text, self.settings.tts_max_chars)
        if not line:
            return
        try:
            audio = await self.tts.synthesize(line)
        except TTSUnavailable as exc:
            log.warning("音声合成を飛ばした: %s", exc)
            return
        if self.muted:
            return
        self.voice.enqueue(guild_id, audio)

    # ------------------------------------------------------------------ コマンド
    def _register_commands(self) -> None:
        group = app_commands.Group(**names.ELF)

        @group.command(**names.RESET)
        async def reset(interaction: discord.Interaction) -> None:
            if not self._is_allowed(interaction.user):
                await interaction.response.send_message("権限がない", ephemeral=True)
                return
            key = (
                f"dm-{interaction.user.id}"
                if interaction.guild is None
                else f"ch-{interaction.channel_id}"
            )

            async def forget() -> None:
                await self.engine.reset(key)
                self.rooms.pop(interaction.channel_id or 0, None)
                log.info("/elf reset by %s (key=%s)", interaction.user, key)

            view = ConfirmView(
                interaction,
                forget,
                working=RESET_WORKING,
                done=RESET_DONE,
                cancelled=RESET_CANCELLED,
                expired=RESET_EXPIRED,
            )
            await interaction.response.send_message(RESET_QUESTION, view=view, ephemeral=True)

        @group.command(**names.MEMORY)
        async def memory(interaction: discord.Interaction) -> None:
            if not self._is_allowed(interaction.user):
                await interaction.response.send_message("権限がない", ephemeral=True)
                return
            store = self.engine.memory
            if store is None:
                await interaction.response.send_message(MEMORY_OFF_MESSAGE, ephemeral=True)
                return
            items = store.items(interaction.user.id)
            if not items:
                await interaction.response.send_message(NO_MEMORY_MESSAGE, ephemeral=True)
                return
            first, *rest = split_message(list_text(items, store.max_items))
            view = MemoryView(interaction, store, interaction.user.id, items)
            await interaction.response.send_message(first, view=view, ephemeral=True)
            for chunk in rest:
                await interaction.followup.send(chunk, ephemeral=True)

        @group.command(**names.MUTE)
        async def mute(interaction: discord.Interaction) -> None:
            if not self._is_allowed(interaction.user):
                await interaction.response.send_message("権限がない", ephemeral=True)
                return
            self.set_muted(True)
            log.info("/elf mute by %s", interaction.user)
            await interaction.response.send_message(MUTE_MESSAGE, ephemeral=True)

        @group.command(**names.UNMUTE)
        async def unmute(interaction: discord.Interaction) -> None:
            if not self._is_allowed(interaction.user):
                await interaction.response.send_message("権限がない", ephemeral=True)
                return
            self.set_muted(False)
            log.info("/elf unmute by %s", interaction.user)
            await interaction.response.send_message(UNMUTE_MESSAGE, ephemeral=True)

        self.tree.add_command(group)

        @self.tree.command(**names.UPDATE)
        async def update_command(interaction: discord.Interaction) -> None:
            await self.handle_update(interaction)
