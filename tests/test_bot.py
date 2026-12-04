"""ElfBot.on_message を偽の Discord メッセージで動かす（ネットワークは使わない）。"""

import asyncio
import contextlib
from types import SimpleNamespace

from elf_elysia.bot.client import (
    BUDGET_MESSAGE,
    BUSY_MESSAGE,
    MONTHLY_BUDGET_MESSAGE,
    RATE_LIMIT_MESSAGE,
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

    async def reply(self, key, parts):
        self.calls.append((key, parts))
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
    content, author_id=1, guild=True, mentions=(), attachments=(), voice=False, role_mentions=()
):
    replies = []
    channel = FakeChannel(555)

    async def reply(text, mention_author=False):
        replies.append(text)

    msg = SimpleNamespace(
        content=content,
        author=SimpleNamespace(id=author_id, bot=False, display_name="ゆーざ"),
        guild=SimpleNamespace(id=9, self_role=SimpleNamespace(id=777)) if guild else None,
        channel=channel,
        mentions=list(mentions),
        role_mentions=list(role_mentions),
        reference=None,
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
        assert parts[0].startswith("[発言者: ゆーざ / 呼び方: 艦長]")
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
        assert len(replies) == 1 and len(channel.sent) >= 1
        assert all(len(x) <= 2000 for x in replies + channel.sent)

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
        self.response = SimpleNamespace(send_message=self._send)
        self.followup = SimpleNamespace(send=self._send)

    async def _send(self, text, ephemeral=False):
        self.sent.append(text)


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
        assert not bot.restart_requested

    asyncio.run(run())
