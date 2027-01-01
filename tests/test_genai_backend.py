"""genai_backend を偽の Gemini クライアントで動かす（ネットワークは使わない）。"""

import asyncio
from types import SimpleNamespace

import pytest

from elf_elysia import genai_backend
from elf_elysia.bot.content import MediaPart
from elf_elysia.engine import ChatEngine
from elf_elysia.genai_backend import SUMMARY_INSTRUCTION, GenAIFactory, HistoryStore
from elf_elysia.persona import PersonaStore
from elf_elysia.usage import Prices, UsageStore


class FakeAPIError(Exception):
    def __init__(self, code, text):
        super().__init__(f"{code} {text}")
        self.code = code


class FakeModels:
    def __init__(self, prompt_tokens=100):
        self.calls = []
        self.fail = []  # 先頭から順に投げる例外
        self.prompt_tokens = prompt_tokens

    async def generate_content(self, model, contents, config):
        self.calls.append(SimpleNamespace(model=model, contents=contents, config=config))
        if self.fail:
            raise self.fail.pop(0)
        if config.system_instruction == SUMMARY_INSTRUCTION:
            text = "- 艦長はコーヒーが好き"
        else:
            text = f"返事{len(self.calls)}"
        usage = SimpleNamespace(
            prompt_token_count=self.prompt_tokens,
            cached_content_token_count=0,
            candidates_token_count=10,
            thoughts_token_count=0,
        )
        return SimpleNamespace(text=text, usage_metadata=usage)


def make(settings, models=None):
    models = models or FakeModels()
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    store = HistoryStore(settings.history_db)
    return GenAIFactory(settings, client=client, store=store), models


def texts(content):
    return [p.text for p in content.parts if p.text is not None]


@pytest.fixture(autouse=True)
def no_wait(monkeypatch):
    monkeypatch.setattr(genai_backend, "RETRY_DELAYS", (0.0, 0.0, 0.0))


def test_history_and_media(settings):
    async def run():
        factory, models = make(settings)
        conv = await factory("conv-1", "あなたは妖精エリ", True)
        img = MediaPart(b"\x89PNG", "image/png", "a.png")
        r1 = await conv.chat(["[発言者: 艦長]\nこれ見て", img])
        assert await r1.text() == "返事1"
        sent = models.calls[0].contents[-1]
        assert sent.parts[1].inline_data.mime_type == "image/png"
        system = models.calls[0].config.system_instruction
        # 毎回変わる日時は、料金が安くなる先頭側に置かず、最後の発言の後ろに付ける
        assert system == "あなたは妖精エリ"
        assert "## いまの日時" in str(models.calls[0].contents[-1])

        r2 = await conv.chat("さっきの画像どうだった？")
        assert await r2.text() == "返事2"
        contents = models.calls[1].contents
        # 2回目は、前の往復（文字だけ）＋今回の発言。画像の中身は送り直さない
        assert [c.role for c in contents] == ["user", "model", "user"]
        assert "[画像: a.png]" in texts(contents[0])[0]
        assert all(p.inline_data is None for c in contents for p in c.parts)
        assert r2.usage_metadata.prompt_token_count == 100

        # 開き直しても履歴は残る。resume=False なら消える
        again = await factory("conv-1", "あなたは妖精エリ", True)
        await (await again.chat("ただいま")).text()
        assert len(models.calls[2].contents) == 5
        fresh = await factory("conv-1", "あなたは妖精エリ", False)
        await (await fresh.chat("はじめまして")).text()
        assert len(models.calls[3].contents) == 1

    asyncio.run(run())


def test_retry_and_fallback(settings):
    async def run():
        settings.model = "model-a"
        settings.fallback_models = "model-b"
        factory, models = make(settings)
        models.fail = [FakeAPIError(503, "UNAVAILABLE")] * 3
        conv = await factory("conv-2", "sys", True)
        assert await (await conv.chat("やあ")).text() == "返事4"
        assert [c.model for c in models.calls] == ["model-a"] * 3 + ["model-b"]

    asyncio.run(run())


def test_rate_limit_is_not_retried(settings):
    async def run():
        factory, models = make(settings)
        models.fail = [FakeAPIError(429, "RESOURCE_EXHAUSTED")]
        conv = await factory("conv-3", "sys", True)
        with pytest.raises(FakeAPIError):
            await (await conv.chat("やあ")).text()
        assert len(models.calls) == 1
        # 失敗した発言は履歴に残さない
        assert factory.store.messages("conv-3") == []

    asyncio.run(run())


def test_compaction(settings, monkeypatch):
    monkeypatch.setattr(genai_backend, "KEEP_RECENT_MESSAGES", 2)

    async def run():
        settings.compaction_tokens = 500
        factory, models = make(settings, FakeModels(prompt_tokens=1000))
        conv = await factory("conv-4", "sys", True)
        for i in range(3):
            await (await conv.chat(f"話{i}")).text()
        # 3回目の送信の前に、直前の入力が 500 を超えていたので要約している
        summary_calls = [
            c for c in models.calls if c.config.system_instruction == SUMMARY_INSTRUCTION
        ]
        assert summary_calls
        assert "艦長はコーヒーが好き" in factory.store.summary("conv-4")
        last = models.calls[-1]
        assert "これまでの会話の覚え書き" in last.config.system_instruction
        assert len(factory.store.messages("conv-4")) <= 4

    asyncio.run(run())


def test_engine_with_genai_backend(settings):
    async def run():
        factory, _ = make(settings)
        persona = PersonaStore(settings.persona_path, settings.resolved_style_dir, 5)
        usage = UsageStore(settings.state_db, Prices(1.0, 10.0))
        engine = ChatEngine(settings, persona, usage, factory=factory)
        r = await engine.reply("ch-1", ["[発言者: 艦長]\nおはよう"])
        assert r.text == "返事1" and r.prompt_tokens == 100 and r.output_tokens == 10
        await engine.close()

    asyncio.run(run())


def test_thinking_level_is_chosen_per_message_and_model(settings):
    async def run():
        settings.thinking_level = "auto"
        settings.model = "gemini-4-hydrogen"
        factory, models = make(settings)
        conv = await factory("conv-5", "sys", True)
        await (await conv.chat("[発言者: 艦長]\nおはよう")).text()
        await (await conv.chat("[発言者: 艦長]\nなぜ空は青いの？")).text()
        levels = [c.config.thinking_config.thinking_level for c in models.calls]
        # おはよう → minimal だが hydrogen は minimal を使えないので LOW
        assert [str(x).split(".")[-1] for x in levels] == ["LOW", "HIGH"]

    asyncio.run(run())


def test_unsupported_thinking_level_falls_back_to_none(settings):
    async def run():
        settings.thinking_level = "high"
        settings.model = "gemini-9-unknown"
        factory, models = make(settings)
        models.fail = [FakeAPIError(400, "INVALID_ARGUMENT. Thinking level HIGH is not supported")]
        conv = await factory("conv-6", "sys", True)
        assert await (await conv.chat("やあ")).text() == "返事2"
        assert models.calls[0].config.thinking_config is not None
        assert models.calls[1].config.thinking_config is None

    asyncio.run(run())


def test_empty_reply_keeps_roles_alternating(settings):
    async def run():
        factory, models = make(settings)

        async def empty(model, contents, config):
            models.calls.append(SimpleNamespace(model=model, contents=contents, config=config))
            return SimpleNamespace(text=None, usage_metadata=None)

        models.generate_content = empty
        conv = await factory("conv-7", "sys", True)
        assert await (await conv.chat("やあ")).text() == ""
        roles = [r for _, r, _ in factory.store.messages("conv-7")]
        assert roles == ["user", "model"]

    asyncio.run(run())
