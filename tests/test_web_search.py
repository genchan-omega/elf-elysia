"""ネット検索（Responses API）を、本物の openai ライブラリと偽の HTTP で確かめる（料金はかからない）。"""

import asyncio
import json
import sqlite3

import httpx2 as httpx
import pytest
from openai import AsyncOpenAI

from elf_elysia import genai_backend, thinking
from elf_elysia.bot.content import MediaPart
from elf_elysia.engine import ChatEngine
from elf_elysia.genai_backend import HistoryStore
from elf_elysia.meta_backend import MetaFactory
from elf_elysia.persona import PersonaStore
from elf_elysia.text import format_sources, normalize_for_tts
from elf_elysia.usage import Prices, UsageStore


def message(text, **extra):
    part = {"type": "output_text", "text": text, "annotations": [], "logprobs": []}
    base = {"id": "m", "type": "message", "role": "assistant", "status": "completed"}
    return {**base, "content": [part], **extra}


def search_call(*urls):
    results = [{"type": "text_result", "title": "t", "url": u, "snippet": "s"} for u in urls]
    action = {"type": "search", "query": "q"}
    base = {"id": "ws", "type": "web_search_call", "status": "completed"}
    return {**base, "action": action, "results": results}


# 2026-12-24 に実際の API が返した形（途中の文・検索・返事が並ぶ）に合わせた
OUTPUT = [
    {"id": "r", "type": "reasoning", "summary": [], "status": "completed"},
    message("これから検索します", phase="commentary"),
    search_call("https://www.example.com/a", "https://www.example.com/b"),
    search_call("https://example.org/c_(d)"),
    message("いちばん新しいのは、5番よ。"),
]


class FakeServer:
    def __init__(self):
        self.calls = []
        self.fail_search = None

    async def __call__(self, request):
        path, body = request.url.path, json.loads(request.content)
        self.calls.append((path, body))
        if path.endswith("/responses"):
            if self.fail_search == "timeout":
                await asyncio.sleep(5)
            if self.fail_search:
                return httpx.Response(self.fail_search, json={"error": {"message": "bad"}})
            usage = {
                "input_tokens": 1000,
                "output_tokens": 300,
                "total_tokens": 1300,
                "input_tokens_details": {"cached_tokens": 400},
                "output_tokens_details": {"reasoning_tokens": 200},
            }
            data = {"id": "x", "object": "response", "created_at": 1, "model": body["model"]}
            data |= {"status": "completed", "output": OUTPUT, "usage": usage}
            data |= {"parallel_tool_calls": True, "tool_choice": "auto", "tools": []}
            return httpx.Response(200, json=data)
        choice = {"index": 0, "finish_reason": "stop"}
        choice["message"] = {"role": "assistant", "content": "検索なしの返事よ。"}
        usage = {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}
        data = {"id": "x", "object": "chat.completion", "created": 1, "model": body["model"]}
        return httpx.Response(200, json=data | {"choices": [choice], "usage": usage})


@pytest.fixture
def server(settings, monkeypatch):
    monkeypatch.setattr(genai_backend, "RETRY_DELAYS", (0.0, 0.0, 0.0))
    settings.backend = "meta"
    settings.web_search = True
    return FakeServer()


def make(settings, server):
    http = httpx.AsyncClient(transport=httpx.MockTransport(server))
    client = AsyncOpenAI(
        api_key="test", base_url="https://api.meta.ai/v1", max_retries=0, http_client=http
    )
    return MetaFactory(settings, client=client, store=HistoryStore(settings.history_db))


def test_search_request_reply_and_cost(settings, server):
    async def run():
        factory = make(settings, server)
        usage = UsageStore(settings.state_db, Prices(1.0, 10.0, 0.5, search_per_1k=2.5))
        persona = PersonaStore(settings.persona_path, settings.resolved_style_dir, 24)
        engine = ChatEngine(settings, persona, usage, factory)
        r = await engine.reply("a", ["[発言者: 艦長]\nラズパイの最新モデルを調べて"])
        assert r.text == (
            "いちばん新しいのは、5番よ。\n\n-# 参考: [example.com](<https://www.example.com/a>)"
            "・[example.org](<https://example.org/c_(d)>)"
        )
        path, body = server.calls[0]
        assert path == "/v1/responses"
        assert body["tools"] == [{"type": "web_search"}] and body["max_tool_calls"] == 3
        assert body["store"] is False and body["reasoning"] == {"effort": "low"}
        assert "web_search でネット検索ができる" in body["input"][-1]["content"][0]["text"]

        # 入力600+400*0.5、出力300、検索2回
        assert r.searches == 2 and usage.get().searches == 2
        assert r.estimated_usd == pytest.approx(0.0008 + 0.003 + 0.005)
        assert usage.month_usd() == pytest.approx(r.estimated_usd)

        # 次の発言には履歴を付ける。参考のリンクは履歴に残さない
        await engine.reply("a", ["[発言者: 艦長]\nその値段はいくらなの？"])
        items = server.calls[1][1]["input"]
        assert [(i["role"], i["content"][0]["type"]) for i in items] == [
            ("user", "input_text"),
            ("assistant", "output_text"),
            ("user", "input_text"),
        ]
        assert items[1]["content"][0]["text"] == "いちばん新しいのは、5番よ。"
        await engine.close()

    asyncio.run(run())


def test_search_is_not_used_for_greetings_media_or_when_off(settings, server):
    async def run():
        factory = make(settings, server)
        conv = await factory("c", "sys", True)
        await (await conv.chat("[発言者: 艦長]\nおはよう")).text()
        image = MediaPart(b"\x89PNG", "image/png", "a.png")
        await (await conv.chat(["[発言者: 艦長]\nこれを調べて", image])).text()
        settings.web_search = False
        await (await conv.chat("[発言者: 艦長]\n最新のニュースは？")).text()
        assert [p for p, _ in server.calls] == ["/v1/chat/completions"] * 3
        for _, body in server.calls:
            assert "tools" not in body
            assert "ネット検索を使えない" in str(body["messages"][-1]["content"])

    asyncio.run(run())


@pytest.mark.parametrize("failure", [400, "timeout"])
def test_failed_search_falls_back_to_plain_reply(settings, server, monkeypatch, failure):
    async def run():
        monkeypatch.setattr(
            MetaFactory, "per_try_timeout", lambda self, search: 0.2 if search else 5.0
        )
        server.fail_search = failure
        conv = await make(settings, server)("c", "sys", True)
        r = await conv.chat("[発言者: 艦長]\n最新のニュースは？")
        assert await r.text() == "検索なしの返事よ。"
        assert [p for p, _ in server.calls] == ["/v1/responses", "/v1/chat/completions"]
        last = str(server.calls[1][1]["messages"][-1]["content"])
        assert "ネット検索を使えない" in last and "web_search" not in last

    asyncio.run(run())


def test_summary_never_searches(settings, server):
    async def run():
        settings.compaction_tokens = 10
        factory = make(settings, server)
        conv = await factory("c", "sys", True)
        for i in range(10):
            factory.store.append("c", "user" if i % 2 == 0 else "model", f"発言{i}")
        factory.store.set_last_prompt_tokens("c", 100)
        await (await conv.chat("[発言者: 艦長]\n最新のニュースは？")).text()
        assert [p for p, _ in server.calls] == ["/v1/chat/completions", "/v1/responses"]
        assert "ネット検索" not in str(server.calls[0][1]["messages"])

    asyncio.run(run())


def test_usage_database_from_older_version_is_upgraded(tmp_path):
    path = tmp_path / "bot.sqlite3"
    old = sqlite3.connect(path)
    old.execute(
        "CREATE TABLE usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0,"
        " prompt_tokens INTEGER NOT NULL DEFAULT 0, cached_tokens INTEGER NOT NULL DEFAULT 0,"
        " output_tokens INTEGER NOT NULL DEFAULT 0, estimated_usd REAL NOT NULL DEFAULT 0)"
    )
    old.execute("INSERT INTO usage VALUES ('2026-12-23', 4, 100, 0, 50, 0.01)")
    old.commit()
    old.close()
    for _ in range(2):  # 2回目に開いても壊れない
        store = UsageStore(path, Prices(1.0, 10.0, search_per_1k=2.5))
        store.record(0, 0, 0, day="2026-12-23", searches=2)
        store.close()
    row = UsageStore(path, Prices(1.0, 10.0)).get("2026-12-23")
    assert (row.calls, row.searches) == (6, 4)
    assert row.estimated_usd == pytest.approx(0.02)


def test_sources_line_is_safe_and_not_spoken():
    line = format_sources(["javascript:alert(1)", "https://a.example/x>)[y", "https://b.example/1"])
    assert line == "\n\n-# 参考: [b.example](<https://b.example/1>)"
    assert format_sources([]) == ""
    assert normalize_for_tts("5番よ。" + line) == "5番よ。"


def test_short_search_request_is_not_minimal():
    assert thinking.choose("[発言者: 艦長]\n円相場を調べて", False).level == "low"
    assert thinking.choose("[発言者: 艦長]\nおはよう", False).level == "minimal"
