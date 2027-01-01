"""ElfBot.on_message を偽の Discord メッセージで動かす（ネットワークは使わない）。"""

import asyncio
import contextlib
from types import SimpleNamespace

from elf_elysia.bot import command_names as names
from elf_elysia.bot.client import (
    BUDGET_MESSAGE,
    BUSY_MESSAGE,
    MONTHLY_BUDGET_MESSAGE,
    MUTE_MESSAGE,
    RATE_LIMIT_MESSAGE,
    RESET_CANCELLED,
    RESET_DONE,
    RESET_EXPIRED,
    RESET_QUESTION,
    RESET_WORKING,
    UNMUTE_MESSAGE,
    ElfBot,
)
from elf_elysia.engine import BudgetExceeded, Reply
from elf_elysia.persona import PersonaStore


class FakeEngine:
    def __init__(self, reply_text="ふふっ、こんにちは♪", raise_budget=False, error=None):
        self.calls = []
        self.reply_text = reply_text
        self.raise_budget = raise_budget
        self.error = error
        self.judged = []
        self.memory = None
        self.answer = "はい"

    async def judge(self, instruction, body):
        self.judged.append(body)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def reply(self, key, parts, *, user_id=None, said=""):
        self.calls.append((key, parts))
        self.said = (user_id, said)
        if self.raise_budget:
            raise BudgetExceeded()
        if self.error:
            raise self.error
        return Reply(self.reply_text)

    def start(self):
        pass


class FakeChannel:
    def __init__(self, cid):
        self.id = cid
        self.sent = []

    @contextlib.asynccontextmanager
    async def typing(self):
        yield

    async def send(self, text):
        self.sent.append(text)


class FakeAttachment:
    def __init__(self, filename, content_type, data):
        self.filename = filename
        self.content_type = content_type
        self.size = len(data)
        self._data = data

    async def read(self):
        return self._data


def make_message(
    content,
    author_id=1,
    guild=True,
    mentions=(),
    attachments=(),
    voice=False,
    role_mentions=(),
    channel_id=555,
    parent_id=None,
    reply_to=None,
    bot=False,
    name="ゆーざ",
):
    channel = FakeChannel(channel_id)
    channel.parent_id = parent_id
    replies = channel.sent

    async def reply(text, mention_author=False):
        raise AssertionError("返信の形では送らない")

    msg = SimpleNamespace(
        content=content,
        author=SimpleNamespace(id=author_id, bot=bot, display_name=name),
        guild=SimpleNamespace(id=9, self_role=SimpleNamespace(id=777)) if guild else None,
        channel=channel,
        mentions=list(mentions),
        role_mentions=list(role_mentions),
        reference=SimpleNamespace(resolved=reply_to) if reply_to is not None else None,
        attachments=list(attachments),
        flags=SimpleNamespace(voice=voice),
        reply=reply,
    )
    return msg, replies, channel


def make_bot(settings, engine):
    persona = PersonaStore(settings.persona_path, settings.resolved_style_dir, 5)
    bot = ElfBot(settings, engine, persona, tts=None)
    bot_user = SimpleNamespace(id=999)
    bot._connection.user = bot_user  # discord.Client.user が返す値
    return bot, bot_user


def test_ignores_unmentioned_guild_message(settings):
    async def run():
        engine = FakeEngine()
        bot, _ = make_bot(settings, engine)
        msg, replies, _ = make_message("ひとりごと")
        await bot.on_message(msg)
        assert engine.calls == [] and replies == []

    asyncio.run(run())


def test_mention_with_image_and_voice(settings):
    async def run():
        engine = FakeEngine()
        bot, me = make_bot(settings, engine)
        atts = [
            FakeAttachment("a.png", "image/png", b"\x89PNG"),
            FakeAttachment("x.gif", "image/gif", b"GIF89a"),
        ]
        msg, replies, _ = make_message("<@999> これ見て", mentions=[me], attachments=atts)
        await bot.on_message(msg)
        assert replies == ["ふふっ、こんにちは♪"]
        key, parts = engine.calls[0]
        assert key == "ch-555"
        assert parts[0].startswith("[発言者: ゆーざ / 呼び方: 艦長 / 日時: ")
        assert "x.gif（image/gif）は未対応" in parts[0] and parts[0].endswith("これ見て")
        assert parts[1].mime_type == "image/png" and len(parts) == 2

        voice, _, _ = make_message(
            "",
            guild=False,
            voice=True,
            attachments=[FakeAttachment("voice-message.ogg", None, b"OggS")],
        )
        await bot.on_message(voice)
        key, parts = engine.calls[1]
        assert key == "dm-1" and "ボイスメッセージ" in parts[0]
        assert parts[1].mime_type.startswith("audio/")

    asyncio.run(run())


def test_allowed_users_and_budget(settings):
    async def run():
        settings.allowed_user_ids = "42"
        settings.__dict__.pop("allowed_users", None)
        engine = FakeEngine(raise_budget=True)
        bot, _ = make_bot(settings, engine)
        stranger, r1, _ = make_message("やあ", author_id=7, guild=False)
        await bot.on_message(stranger)
        assert engine.calls == [] and r1 == []
        owner, r2, _ = make_message("やあ", author_id=42, guild=False)
        await bot.on_message(owner)
        assert r2 == [BUDGET_MESSAGE]

    asyncio.run(run())


def test_long_reply_is_split(settings):
    async def run():
        engine = FakeEngine(reply_text="あ。" * 1500)
        bot, _ = make_bot(settings, engine)
        msg, replies, channel = make_message("長く話して", guild=False)
        await bot.on_message(msg)
        assert len(replies) >= 2 and all(len(x) <= 2000 for x in replies)

    asyncio.run(run())


def test_prepaid_balance_exhausted(settings):
    async def run():
        engine = FakeEngine(error=RuntimeError("402 Payment Required"))
        bot, _ = make_bot(settings, engine)
        msg, replies, _ = make_message("やあ", guild=False)
        await bot.on_message(msg)
        assert replies == [MONTHLY_BUDGET_MESSAGE]

    asyncio.run(run())


def test_rate_limited(settings):
    async def run():
        engine = FakeEngine(error=RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded"))
        bot, _ = make_bot(settings, engine)
        msg, replies, _ = make_message("やあ", guild=False)
        await bot.on_message(msg)
        assert replies == [RATE_LIMIT_MESSAGE]

    asyncio.run(run())


def test_model_overloaded(settings):
    async def run():
        for err in (TimeoutError(), RuntimeError("Error 503, Message: high demand")):
            engine = FakeEngine(error=err)
            bot, _ = make_bot(settings, engine)
            msg, replies, _ = make_message("やあ", guild=False)
            await bot.on_message(msg)
            assert replies == [BUSY_MESSAGE]

    asyncio.run(run())


def test_mention_of_bot_role(settings):
    """招待時に作られる同名のロールへのメンションにも返事をする。"""

    async def run():
        engine = FakeEngine()
        bot, _ = make_bot(settings, engine)
        msg, replies, _ = make_message("<@&777> ハーイ♪", role_mentions=[SimpleNamespace(id=777)])
        await bot.on_message(msg)
        assert replies == ["ふふっ、こんにちは♪"]
        assert engine.calls[0][1][0].endswith("ハーイ♪")

        other, replies2, _ = make_message("<@&888> ハーイ", role_mentions=[SimpleNamespace(id=888)])
        await bot.on_message(other)
        assert replies2 == [] and len(engine.calls) == 1

    asyncio.run(run())


class FakeInteraction:
    def __init__(self, user_id):
        self.user = SimpleNamespace(id=user_id)
        self.application_id = 999
        self.token = "interaction-token"
        self.sent = []
        self.guild = None
        self.channel_id = 555
        self.ephemeral = None
        self.view = None
        self.response = SimpleNamespace(send_message=self._send, edit_message=self._edit)
        self.edit_original_response = self._edit
        self.followup = SimpleNamespace(send=self._send)

    async def _send(self, text, ephemeral=False, view=None):
        self.sent.append(text)
        self.ephemeral = ephemeral
        self.view = view

    async def _edit(self, content, view="unchanged"):
        self.sent.append(content)
        if view != "unchanged":
            self.view = view


def test_update_command_admin_only(settings, monkeypatch):
    from elf_elysia import updater

    async def run():
        bot, _ = make_bot(settings, FakeEngine())

        async def app_info():
            return SimpleNamespace(team=None, owner=SimpleNamespace(id=42))

        monkeypatch.setattr(bot, "application_info", app_info)
        calls = []

        async def fake_update():
            calls.append(1)
            return updater.UpdateResult(
                True, changed=False, old="abc", new="abc", message="すでに最新"
            )

        monkeypatch.setattr(updater, "update", fake_update)

        stranger = FakeInteraction(7)
        await bot.handle_update(stranger)
        assert calls == [] and "管理者だけ" in stranger.sent[0]

        owner = FakeInteraction(42)
        await bot.handle_update(owner)
        assert calls == [1] and any("すでに最新" in t for t in owner.sent)
        assert not bot.restart_requested  # 最新なら再起動しない

        async def fake_changed():
            return updater.UpdateResult(
                True, changed=True, old="abc", new="def", message="更新した"
            )

        async def fake_close():
            calls.append("close")

        monkeypatch.setattr(updater, "update", fake_changed)
        monkeypatch.setattr(bot, "close", fake_close)
        await bot.handle_update(FakeInteraction(42))
        assert bot.restart_requested and calls[-1] == "close"
        assert bot.tree.get_command(names.UPDATE["name"]).parameters == []

    asyncio.run(run())


def replied_message(
    author_id,
    content="前の発言\n2行目",
    name="だれか",
    bot=False,
    attachments=(),
    reply_to=None,
    mid=1,
):
    from unittest import mock

    import discord

    m = mock.Mock(spec=discord.Message)
    m.id = mid
    m.author = SimpleNamespace(id=author_id, display_name=name, bot=bot)
    m.content = m.clean_content = content
    m.attachments = list(attachments)
    m.embeds, m.mentions, m.role_mentions, m.guild = [], [], [], None
    m.channel = SimpleNamespace(id=555)
    m.flags = SimpleNamespace(voice=False)
    m.reference = reply_to
    return m


def test_talk_channel_threads_and_others(settings):
    """会話用のチャンネル（とその中のスレッド）ではメンションなしで返事をし、他の人宛てには割り込まない。"""

    async def run():
        settings.channel_ids = "555"
        settings.__dict__.pop("talk_channels", None)
        engine = FakeEngine()
        bot, me = make_bot(settings, engine)

        plain, r1, _ = make_message("ただいま")
        await bot.on_message(plain)
        assert r1 == ["ふふっ、こんにちは♪"]

        thread, r2, _ = make_message("スレッドでも話そ", channel_id=8888, parent_id=555)
        await bot.on_message(thread)
        assert r2 == ["ふふっ、こんにちは♪"]

        other_user = SimpleNamespace(id=12345)
        to_oniya, r3, _ = make_message("<@12345> 明日の予定は？", mentions=[other_user])
        await bot.on_message(to_oniya)
        assert r3 == []

        # 話している最中の相手が、他の人の発言に返信したときは、判定に任せる
        engine.answer = "いいえ"
        reply_other, r4, _ = make_message("それな", reply_to=replied_message(12345))
        await bot.on_message(reply_other)
        assert r4 == [] and len(engine.judged) == 3
        engine.answer = "はい"

        # 他の人宛てでも、エリへのメンションがあれば返事をする
        both, r5, _ = make_message("<@999> <@12345> 二人ともどう思う？", mentions=[me, other_user])
        await bot.on_message(both)
        assert r5 == ["ふふっ、こんにちは♪"]

        # 会話用でないチャンネルは、メンションか返信が必要
        elsewhere, r6, _ = make_message("ひとりごと", channel_id=777)
        await bot.on_message(elsewhere)
        assert r6 == []
        reply_me, r7, _ = make_message("続き", channel_id=777, reply_to=replied_message(999))
        await bot.on_message(reply_me)
        assert r7 == ["ふふっ、こんにちは♪"]
        # 返信先の改行は1行に詰める
        assert "[返信先の発言（エリ）: 前の発言 2行目]" in engine.calls[-1][1][0]

    asyncio.run(run())


def test_reset_command_requires_allowed_user(settings):
    async def run():
        settings.allowed_user_ids = "42"
        settings.__dict__.pop("allowed_users", None)
        bot, _ = make_bot(settings, FakeEngine())
        cmd = bot.tree.get_command(names.ELF["name"]).get_command(names.RESET["name"])
        stranger = FakeInteraction(7)
        await cmd.callback(stranger)
        assert stranger.sent == ["権限がない"]

    asyncio.run(run())


def test_status_is_recalculated_every_minute(settings, monkeypatch):
    from elf_elysia.bot import client

    async def run():
        assert client.STATUS_INTERVAL == 60
        bot, _ = make_bot(settings, FakeEngine())
        waits, updates = [], []

        async def fake_sleep(seconds):
            waits.append(seconds)
            if len(waits) > 3:
                raise asyncio.CancelledError

        async def update_status():
            updates.append(1)

        monkeypatch.setattr(client.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(bot, "update_status", update_status)
        with contextlib.suppress(asyncio.CancelledError):
            await bot._status_loop()
        assert waits == [60] * 4 and len(updates) == 3

    asyncio.run(run())


def test_status_shows_remaining_budget(settings, monkeypatch):
    from elf_elysia.usage import Prices, UsageStore

    async def run():
        settings.monthly_budget_usd = 3.0
        engine = FakeEngine()
        engine.usage = UsageStore(settings.state_db, Prices(1.0, 10.0))
        bot, _ = make_bot(settings, engine)
        shown = []

        async def change_presence(activity):
            shown.append(activity.name)

        monkeypatch.setattr(bot, "change_presence", change_presence)
        await bot.update_status()
        await bot.update_status()  # 変わらなければ送り直さない
        assert shown == ["Balance: $3.00"]
        engine.usage.record(prompt=1_230_000, cached=0, output=0)
        engine.usage.record(prompt=9_000_000, cached=0, output=0, day="1999-01-01")
        msg, replies, _ = make_message("やあ", guild=False)
        await bot.on_message(msg)  # 返事のあとに更新する
        assert replies and shown[-1] == "Balance: $1.77"
        engine.usage.record(prompt=5_000_000, cached=0, output=0)
        await bot.update_status()
        assert shown[-1] == "Balance: $0.00"

        async def broken(activity):
            raise RuntimeError("not connected")

        monkeypatch.setattr(bot, "change_presence", broken)
        bot._status_text = None
        await bot.update_status()  # 失敗しても例外を出さない

    asyncio.run(run())


def test_mute_until_unmute(settings):
    """/elf mute の間は API も呼ばず、起動し直しても /elf unmute まで黙っている。"""

    async def run():
        engine = FakeEngine()
        bot, _ = make_bot(settings, engine)
        elf = bot.tree.get_command(names.ELF["name"])
        mute, unmute = elf.get_command(names.MUTE["name"]), elf.get_command(names.UNMUTE["name"])
        assert mute.parameters == [] and unmute.parameters == []

        await unmute.callback(FakeInteraction(1))  # 黙っていないときに使っても壊れない
        for _ in range(2):  # 続けて2回使っても同じ
            i = FakeInteraction(1)
            await mute.callback(i)
            assert i.sent == [MUTE_MESSAGE]
        msg, replies, _ = make_message("やあ", guild=False)
        await bot.on_message(msg)
        assert replies == [] and engine.calls == []

        bot, _ = make_bot(settings, engine)  # 起動し直す
        await bot.on_message(msg)
        assert replies == [] and engine.calls == []

        i = FakeInteraction(1)
        await bot.tree.get_command(names.ELF["name"]).get_command(names.UNMUTE["name"]).callback(i)
        assert i.sent == [UNMUTE_MESSAGE]
        await bot.on_message(msg)
        assert replies == ["ふふっ、こんにちは♪"]
        assert not make_bot(settings, engine)[0].muted

    asyncio.run(run())


def test_mute_stops_reply_in_progress(settings):
    """返事を作っている途中や、分けて送っている途中で黙らせたら、残りを送らない。"""

    async def run():
        for error in (None, RuntimeError("503")):
            bot, _ = make_bot(settings, FakeEngine(error=error))
            original = bot.engine.reply

            async def reply(key, parts, bot=bot, original=original, **kw):
                bot.set_muted(True)
                return await original(key, parts)

            bot.engine.reply = reply
            msg, replies, channel = make_message("やあ", guild=False)
            await bot.on_message(msg)
            assert replies == [] and channel.sent == []
            bot.set_muted(False)

        bot, _ = make_bot(settings, FakeEngine(reply_text="あ。" * 3000))
        msg, _, channel = make_message("長く話して", guild=False)

        async def first_chunk(text):
            channel.sent.append(text)
            bot.set_muted(True)

        channel.send = first_chunk
        await bot.on_message(msg)
        assert len(channel.sent) == 1

    asyncio.run(run())


def test_mute_requires_allowed_user(settings):
    async def run():
        settings.allowed_user_ids = "42"
        settings.__dict__.pop("allowed_users", None)
        bot, _ = make_bot(settings, FakeEngine())
        for command, before in ((names.MUTE, False), (names.UNMUTE, True)):
            bot.set_muted(before)
            stranger = FakeInteraction(7)
            await (
                bot.tree.get_command(names.ELF["name"])
                .get_command(command["name"])
                .callback(stranger)
            )
            assert stranger.sent == ["権限がない"] and bot.muted is before

    asyncio.run(run())


def test_mute_stops_voice(settings):
    from elf_elysia.bot.voice import GuildVoice

    async def run():
        bot, _ = make_bot(settings, FakeEngine())
        stopped = []
        gv = GuildVoice.__new__(GuildVoice)
        gv.voice_client = SimpleNamespace(stop=lambda: stopped.append(1))
        gv.queue = asyncio.Queue()
        gv.queue.put_nowait(b"wav")
        bot.voice._guilds[9] = gv
        bot.set_muted(True)
        assert stopped == [1] and gv.queue.empty()

    asyncio.run(run())


def test_reset_asks_before_forgetting(settings):
    """/elf reset は「はい」を押すまで何も消さない。「いいえ」と時間切れでは消さない。"""

    async def run():
        engine = FakeEngine()
        forgotten = []

        async def reset(key):
            forgotten.append(key)

        engine.reset = reset
        bot, _ = make_bot(settings, engine)
        cmd = bot.tree.get_command(names.ELF["name"]).get_command(names.RESET["name"])

        async def ask(guild=None):
            bot.rooms[555] = "覚えている発言"
            i = FakeInteraction(1)
            i.guild = guild
            await cmd.callback(i)
            assert i.sent == [RESET_QUESTION] and i.ephemeral and forgotten == []
            assert [b.label for b in i.view.children] == ["はい", "いいえ"]
            return i, i.view

        i, view = await ask()
        press = FakeInteraction(1)
        await view.no.callback(press)
        assert press.sent == [RESET_CANCELLED] and press.view is None and view.is_finished()
        assert forgotten == [] and 555 in bot.rooms

        i, view = await ask()
        await view.on_timeout()
        assert i.sent[-1] == RESET_EXPIRED and i.view is None
        assert forgotten == [] and 555 in bot.rooms

        i, view = await ask(guild=SimpleNamespace(id=9))
        press = FakeInteraction(1)
        await view.yes.callback(press)
        assert press.sent == [RESET_WORKING, RESET_DONE] and press.view is None
        assert view.is_finished() and forgotten == ["ch-555"] and 555 not in bot.rooms

        forgotten.clear()
        i, view = await ask()  # DM では、その人との会話だけ
        await view.yes.callback(FakeInteraction(1))
        assert forgotten == ["dm-1"]

    asyncio.run(run())
