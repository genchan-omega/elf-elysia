"""ChatEngine を偽の Agent で動かし、会話の保持・上限・リセット・費用上限を確認する。"""

import asyncio
from types import SimpleNamespace

import pytest

from elf_elysia.engine import BudgetExceeded, ChatEngine, conversation_id_for, is_payment_required
from elf_elysia.persona import PersonaStore
from elf_elysia.usage import Prices, UsageStore


class FakeResponse:
    def __init__(self, text, usage):
        self._text = text
        self.usage_metadata = usage

    async def text(self):
        return self._text


class FakeAgent:
    def __init__(self, conv_id, prompt, log):
        self.conv_id = conv_id
        self.prompt = prompt
        self.closed = False
        self.log = log
        self.turns = 0

    async def chat(self, prompt):
        self.turns += 1
        self.log.append(("chat", self.conv_id, prompt))
        usage = SimpleNamespace(
            prompt_token_count=1000,
            cached_content_token_count=400,
            candidates_token_count=50,
            thoughts_token_count=10,
        )
        return FakeResponse(f" reply{self.turns} ", usage)

    async def close(self):
        self.closed = True
        self.log.append(("close", self.conv_id, None))


def make_engine(settings, fail_resume=False):
    log = []
    agents = []

    async def factory(conv_id, prompt, resume):
        if fail_resume and resume:
            raise RuntimeError("resume failed")
        a = FakeAgent(conv_id, prompt, log)
        agents.append(a)
        return a

    persona = PersonaStore(settings.persona_path, settings.resolved_style_dir, 10)
    usage = UsageStore(settings.state_db, Prices(1.0, 10.0, 0.25))
    engine = ChatEngine(settings, persona, usage, factory=factory)
    return engine, agents, log


def test_conversation_id_format():
    cid = conversation_id_for("ch-1", 0)
    assert len(cid) >= 32 and all(c.isalnum() or c == "-" for c in cid)
    assert cid != conversation_id_for("ch-1", 1)
    assert cid == conversation_id_for("ch-1", 0)


def test_reply_reuses_agent_and_records_usage(settings):
    async def run():
        engine, agents, _ = make_engine(settings)
        r1 = await engine.reply("ch-1", ["こんにちは"])
        r2 = await engine.reply("ch-1", ["元気？"])
        assert (r1.text, r2.text) == ("reply1", "reply2")
        assert len(agents) == 1
        # 単発の入力はリストではなく要素そのものを渡す
        assert agents[0].log[0][2] == "こんにちは"
        u = engine.usage.get()
        assert u.calls == 2 and u.prompt_tokens == 2000 and u.output_tokens == 120
        # (600 + 400*0.25) * 1 + 60 * 10 = 1300 → 0.0013 USD/回
        assert abs(u.estimated_usd - 0.0026) < 1e-9
        await engine.close()
        assert agents[0].closed

    asyncio.run(run())


def test_lru_eviction(settings):
    async def run():
        engine, agents, _ = make_engine(settings)  # max_agents=2
        await engine.reply("a", ["1"])
        await engine.reply("b", ["1"])
        await engine.reply("a", ["2"])  # a を最近使ったことにする
        await engine.reply("c", ["1"])  # b が閉じられるはず
        closed = {x.conv_id for x in agents if x.closed}
        assert closed == {conversation_id_for("b", 0)}
        assert engine.open_conversations == 2
        # b を再び使うと、同じ conversation_id で開き直す（SDK 側で履歴を再開）
        await engine.reply("b", ["2"])
        assert agents[-1].conv_id == conversation_id_for("b", 0)
        await engine.close()

    asyncio.run(run())


def test_reset_changes_conversation_id(settings):
    async def run():
        engine, agents, _ = make_engine(settings)
        await engine.reply("a", ["1"])
        await engine.reset("a")
        assert agents[0].closed
        await engine.reply("a", ["2"])
        assert agents[1].conv_id == conversation_id_for("a", 1)
        await engine.close()

    asyncio.run(run())


def test_resume_failure_falls_back_to_new_conversation(settings):
    async def run():
        engine, agents, _ = make_engine(settings, fail_resume=True)
        r = await engine.reply("a", ["1"])
        assert r.text == "reply1"
        assert agents[0].conv_id == conversation_id_for("a", 1)
        await engine.close()

    asyncio.run(run())


def test_budget(settings):
    async def run():
        engine, _, _ = make_engine(settings)
        engine.usage.record(prompt=1_000_000, cached=0, output=0)  # 1 USD
        with pytest.raises(BudgetExceeded):
            await engine.reply("a", ["1"])
        await engine.close()

    asyncio.run(run())


def test_prompt_change_reopens_agent(settings, tmp_path):
    async def run():
        style = settings.resolved_style_dir
        style.mkdir(parents=True, exist_ok=True)
        engine, agents, _ = make_engine(settings)
        await engine.reply("a", ["1"])
        (style / "fewshot.jsonl").write_text('{"text": "新しい例文ですわ"}\n', encoding="utf-8")
        await engine.reply("a", ["2"])
        assert len(agents) == 2 and agents[0].closed
        assert "新しい例文ですわ" in agents[1].prompt
        assert agents[1].conv_id == agents[0].conv_id
        await engine.close()

    asyncio.run(run())


def test_concurrent_messages_same_channel_are_serialized(settings):
    async def run():
        engine, agents, _ = make_engine(settings)
        results = await asyncio.gather(*(engine.reply("a", [str(i)]) for i in range(5)))
        assert sorted(r.text for r in results) == [f"reply{i}" for i in range(1, 6)]
        assert len(agents) == 1
        await engine.close()

    asyncio.run(run())


def test_monthly_budget(settings):
    async def run():
        settings.daily_budget_usd = 0  # 1日の上限は無効
        settings.monthly_budget_usd = 2.0
        engine, _, _ = make_engine(settings)
        month = engine.usage.get().day[:7]
        engine.usage.record(prompt=1_000_000, cached=0, output=0, day=f"{month}-01")
        engine.usage.record(prompt=1_000_000, cached=0, output=0, day=f"{month}-02")
        engine.usage.record(prompt=5_000_000, cached=0, output=0, day="1999-01-01")
        assert engine.usage.month_usd() == pytest.approx(2.0)
        with pytest.raises(BudgetExceeded) as e:
            await engine.reply("a", ["1"])
        assert e.value.period == "month"
        await engine.close()

    asyncio.run(run())


def test_payment_required_detection():
    assert is_payment_required(RuntimeError("HTTP 402 Payment Required"))
    assert not is_payment_required(RuntimeError("HTTP 429 Too Many Requests"))


def test_antigravity_config_passes_api_key_to_all_models(settings, monkeypatch):
    """SDK が自動で加える既定モデル（画像生成用）にも API キーが渡ることを確認する。"""
    from pydantic import SecretStr

    from elf_elysia.engine import AntigravityFactory

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    settings.gemini_api_key = SecretStr("test-key-not-real")
    config = AntigravityFactory(settings).build_config(
        conversation_id_for("a", 0), "system", resume=True
    )
    assert len(config.models) >= 1
    for m in config.models:
        m.endpoint.validate_endpoint()  # キーが無ければ ValueError
    assert config.capabilities.enabled_tools == []
