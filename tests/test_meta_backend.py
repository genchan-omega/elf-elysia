"""meta_backend を偽の OpenAI 互換クライアントで動かす（ネットワークは使わない）。"""

import asyncio
import base64
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from elf_elysia import genai_backend, meta_backend
from elf_elysia.bot.content import AttachmentInfo, MediaPart, decide_attachment
from elf_elysia.engine import make_factory
from elf_elysia.genai_backend import HistoryStore
from elf_elysia.meta_backend import MetaFactory, to_openai_part


class FakeStatusError(Exception):
    def __init__(self, status, text):
        super().__init__(f"Error code: {status} - {text}")
        self.status_code = status


class FakeCompletions:
    def __init__(self):
        self.calls = []
        self.fail = []
        self.replies = []  # 指定したら、この順に返す

    async def create(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise self.fail.pop(0)
        usage = SimpleNamespace(
            prompt_tokens=100,
            completion_tokens=50,
            prompt_tokens_details=SimpleNamespace(cached_tokens=20),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=30),
        )
        text = self.replies.pop(0) if self.replies else f"返事{len(self.calls)}"
        msg = SimpleNamespace(content=text)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")], usage=usage
        )


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(genai_backend, "RETRY_DELAYS", (0.0, 0.0, 0.0))


def make(settings):
    settings.backend = "meta"
    fake = FakeCompletions()
    client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
    return MetaFactory(settings, client=client, store=HistoryStore(settings.history_db)), fake


def test_conversation_request_shape_and_usage(settings):
    async def run():
        factory, fake = make(settings)
        conv = await factory("m-1", "あなたは妖精エリ", True)
        img = MediaPart(b"\x89PNG", "image/png", "a.png")
        r = await conv.chat(["[発言者: 艦長]\nこれ見て", img])
        assert await r.text() == "返事1"
        # 思考の分は出力から分けて数え、足すと completion_tokens に一致する
        u = r.usage_metadata
        assert (u.prompt_token_count, u.cached_content_token_count) == (100, 20)
        assert (u.candidates_token_count, u.thoughts_token_count) == (20, 30)
        first = fake.calls[0]
        assert first["model"] == "muse-ember-1.1" and first["reasoning_effort"] == "medium"
        assert first["max_completion_tokens"] == settings.max_output_tokens + 4096
        assert "tools" not in first
        system, user = first["messages"]
        assert system["role"] == "system" and system["content"].startswith("あなたは妖精エリ")
        assert user["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")

        await (await conv.chat("[発言者: 艦長]\nおはよう")).text()
        messages = fake.calls[1]["messages"]
        assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
        assert "[画像: a.png]" in messages[1]["content"]  # 画像の中身は送り直さない
        assert fake.calls[1]["reasoning_effort"] == "minimal"

    asyncio.run(run())


def test_only_muse_models_are_used(settings):
    settings.model = "gemini-3.5-flash-lite"
    settings.fallback_models = "gemini-3.1-flash-lite, muse-spark-1.3"
    factory, _ = make(settings)
    assert factory.models == ["muse-spark-1.3"]
    settings.fallback_models = "gemini-3.1-flash-lite"
    assert factory.models == ["muse-ember-1.1"]


def test_retry_fallback_and_rate_limit(settings):
    async def run():
        settings.fallback_models = "muse-spark-1.3"
        factory, fake = make(settings)
        fake.fail = [FakeStatusError(503, "overloaded")] * 3
        conv = await factory("m-2", "sys", True)
        assert await (await conv.chat("やあ")).text() == "返事4"
        assert [c["model"] for c in fake.calls] == ["muse-ember-1.1"] * 3 + ["muse-spark-1.3"]

        fake.calls.clear()
        fake.fail = [FakeStatusError(429, "rate limit")]
        with pytest.raises(FakeStatusError):
            await (await conv.chat("やあ")).text()
        assert len(fake.calls) == 1

        fake.calls.clear()
        fake.fail = [FakeStatusError(400, "invalid reasoning_effort")]
        await (await conv.chat("やあ")).text()
        assert "reasoning_effort" in fake.calls[0] and "reasoning_effort" not in fake.calls[1]

    asyncio.run(run())


def test_parts_for_documents_and_wav():
    async def run():
        pdf = await to_openai_part(MediaPart(b"%PDF", "application/pdf", "a.pdf"))
        assert pdf["file"]["filename"] == "a.pdf"
        txt = await to_openai_part(MediaPart("メモ".encode(), "text/plain", "a.txt"))
        assert txt["type"] == "text" and "メモ" in txt["text"]
        vid = await to_openai_part(MediaPart(b"v", "video/mp4", "a.mp4"))
        assert vid["video_url"]["url"].startswith("data:video/mp4;base64,")
        wav = await to_openai_part(MediaPart(b"RIFF", "audio/wav", "a.wav"))
        assert wav["input_audio"] == {"data": base64.b64encode(b"RIFF").decode(), "format": "wav"}

    asyncio.run(run())


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が無い")
def test_voice_message_is_converted_to_mp3():
    cmd = "ffmpeg -loglevel error -f lavfi -i sine=d=0.5 -c:a libopus -f ogg pipe:1"
    ogg = subprocess.run(cmd.split(), capture_output=True, check=True, timeout=20).stdout
    part = asyncio.run(to_openai_part(MediaPart(ogg, "audio/ogg", "voice-message.ogg")))
    mp3 = base64.b64decode(part["input_audio"]["data"])
    assert part["input_audio"]["format"] == "mp3"
    assert mp3[:3] == b"ID3" or mp3[0] == 0xFF
    with pytest.raises(RuntimeError, match="変換できなかった"):
        asyncio.run(meta_backend.to_mp3(b"not audio"))


def test_heic_is_refused_only_for_meta():
    info = AttachmentInfo("a.heic", "image/heic", 10)
    assert decide_attachment(info, 1000, "genai").accepted
    d = decide_attachment(info, 1000, "meta")
    assert not d.accepted and "未対応" in (d.reason or "")


def test_make_factory(settings):
    settings.backend = "meta"
    assert isinstance(make_factory(settings), MetaFactory)


def test_reply_with_stray_word_is_fixed_once(settings):
    async def run():
        factory, fake = make(settings)
        conv = await factory("m-stray", "あなたは妖精エリ", True)
        fake.replies = [
            "画質を落としてみて。それ eas と、もうひとつ。",
            "画質を落としてみて。それと、もうひとつ。",
        ]
        r = await conv.chat("[発言者: 艦長]\n動画が重い")
        assert await r.text() == "画質を落としてみて。それと、もうひとつ。"
        assert len(fake.calls) == 2
        assert r.usage_metadata.prompt_token_count == 200  # 直した分も費用に数える
        assert "eas" not in str(factory.store.messages("m-stray"))

        # 直せなかったら、最初の返事を使う
        fake.replies = ["あたしが犯인을見つけるわ。"]
        original = fake.create

        async def fail_second(**kw):
            if len(fake.calls) >= 3:
                raise FakeStatusError(400, "bad request")
            return await original(**kw)

        fake.create = fail_second
        r = await conv.chat("[発言者: 艦長]\n原因は？")
        assert await r.text() == "あたしが犯인을見つけるわ。"

    asyncio.run(run())
