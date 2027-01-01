"""長期記憶と、会話できる場所の限定（偽のモデルを使い、料金はかからない）。"""

import asyncio
import json
import time
from types import SimpleNamespace

from test_bot import FakeEngine, FakeInteraction, make_bot, make_message
from test_genai_backend import FakeModels, make

from elf_elysia import engine as engine_module
from elf_elysia import memory as memory_module
from elf_elysia.bot import command_names as names
from elf_elysia.bot.client import NO_MEMORY_MESSAGE
from elf_elysia.engine import ChatEngine
from elf_elysia.memory import INSTRUCTION, MemoryStore, asks_to_remember, parse_changes
from elf_elysia.persona import PersonaStore
from elf_elysia.usage import Prices, UsageStore


def store_with(tmp_path, *texts, user_id=1, max_items=50):
    store = MemoryStore(tmp_path / "memory.sqlite3", max_items)
    store.apply(user_id, {"add": [{"text": t} for t in texts], "update": [], "delete": []})
    return store


def test_apply_checks_what_the_model_wrote(tmp_path):
    store = store_with(tmp_path, "艦長はコーヒーが苦手", "艦長は猫が好き", max_items=4)
    coffee, cat = store.items(1)
    done = store.apply(
        1,
        {
            "delete": [cat.id, 999, "1", None],
            "update": [
                {"id": coffee.id, "text": "艦長はコーヒーが好き"},
                {"id": 999, "text": "無い番号"},
            ],
            "add": [
                {"text": "艦長はコーヒーが好き"},  # 同じ内容
                {"text": "艦長のパスワードは abc"},
                {"text": "鍵は sk_abcdefghijklmnopqrstuvwxyz"},
                {"text": "電話は 090-1234-5678"},
                {"text": "a@example.com に送る"},
                {"text": "あ" * 101},
                {"text": "終わった予定", "until": "2020-01-01"},
                {"text": "日付の形が違う", "until": "来週"},
                "文字だけ",
                {"text": "艦長は 2999-01-31 10時に発表する", "until": "2999-01-31"},
                {"text": "3件目"},
                {"text": "4件目"},
                {"text": "上限を超える"},
            ],
        },
    )
    assert done == {"add": 3, "update": 1, "delete": 1}
    assert [str(m) for m in store.items(1)] == [
        "艦長はコーヒーが好き",
        "艦長は 2999-01-31 10時に発表する（2999-01-31 まで）",
        "3件目",
        "4件目",
    ]
    # ほかの人の記憶は、見えないし消せない
    assert store.items(2) == [] and store.note(2) == ""
    assert not store.delete(2, coffee.id)


def test_expired_memory_disappears(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path / "memory.sqlite3")
    item = {"text": "艦長はゼミで発表する", "until": "2999-01-31"}
    store.apply(1, {"add": [item], "update": [], "delete": []})
    assert "ゼミ" in store.note(1)
    monkeypatch.setattr(memory_module, "today_jst", lambda: "2999-02-01")
    assert store.items(1) == [] and store.note(1) == ""


def test_parse_and_request_words():
    assert parse_changes('```json\n{"add": [{"text": "a"}], "delete": null}\n```') == {
        "add": [{"text": "a"}],
        "update": [],
        "delete": [],
    }
    for bad in ("ありません", "[1]", '{"add": 1}', "{壊れた}"):
        try:
            parse_changes(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    for text in ("これ覚えておいて", "覚えといて", "忘れないでね", "コーヒーの話は忘れて"):
        assert asks_to_remember(text), text
    for text in ("昨日の話、覚えてる？", "覚えていますか", "宿題を忘れてた", "おはよう"):
        assert not asks_to_remember(text), text


def test_due_after_idle_or_enough(tmp_path):
    store = MemoryStore(tmp_path / "memory.sqlite3")
    store.pend(1, "おはよう", "おはよう♪")
    assert store.due() == []
    for i in range(20):
        store.pend(2, f"発言{i}", "うん")
    assert store.due() == [2]
    store._conn.execute("UPDATE pending SET created_at = ?", (time.time() - 601,))
    assert sorted(store.due()) == [1, 2]
    for i in range(100):
        store.pend(1, f"発言{i}", "うん")
    body, last = store.question(1)
    assert body.count("相手: ") == 60 and "発言99" in body and "発言39" not in body
    store.pend(1, "調べている間の発言", "うん")
    store.clear_pending(1, last)
    assert "調べている間の発言" in store.question(1)[0]


class MemoryModels(FakeModels):
    """長期記憶の質問には、決めた答えを返す。"""

    answer = ""

    async def generate_content(self, model, contents, config):
        response = await super().generate_content(model, contents, config)
        if config.system_instruction == INSTRUCTION:
            response.text = self.answer
        return response


def make_engine(settings):
    factory, models = make(settings, MemoryModels())
    usage = UsageStore(settings.state_db, Prices(1.0, 10.0))
    persona = PersonaStore(settings.persona_path, settings.resolved_style_dir, 5)
    memory = MemoryStore(settings.memory_db)
    return ChatEngine(settings, persona, usage, factory, memory=memory), models


def test_remember_then_reset_then_other_channel(settings):
    async def run():
        engine, models = make_engine(settings)
        models.answer = json.dumps({"add": [{"text": "艦長はコーヒーが苦手", "until": None}]})
        said = "コーヒーが苦手なの、覚えておいて"
        await engine.reply("ch-1", [f"[発言者: 艦長]\n{said}"], user_id=1, said=said)
        await engine._learning[1]
        question = str(models.calls[1].contents)
        assert said in question and "いまの日時" not in question
        assert engine.memory.question(1) is None  # 調べ終わった発言は残さない
        assert engine.usage.get().calls == 2  # 覚えるための呼び出しも費用に数える

        await engine.reset("ch-1")
        for key in ("ch-1", "ch-2"):
            await engine.reply(key, ["[発言者: 艦長]\nおはよう"], user_id=1, said="おはよう")
            call = models.calls[-1]
            assert "- 艦長はコーヒーが苦手" in call.config.system_instruction
            assert said not in str(call.contents)
        # 続けて話したとき、先頭側（人格・記憶）は同じ文のまま
        before = models.calls[-1].config.system_instruction
        await engine.reply("ch-2", ["[発言者: 艦長]\n元気？"], user_id=1, said="元気？")
        assert models.calls[-1].config.system_instruction == before
        # 別の人と、ほかの bot には渡さない
        for user_id in (2, None):
            await engine.reply("ch-2", ["[発言者: 別の人]\nやあ"], user_id=user_id)
            assert "コーヒー" not in models.calls[-1].config.system_instruction
        await engine.close()

    asyncio.run(run())


def test_broken_answers_are_given_up(settings, monkeypatch):
    async def run():
        monkeypatch.setattr(engine_module, "MEMORY_RETRY_AFTER", 0.0)
        engine, models = make_engine(settings)
        models.answer = "覚えることはありません"
        engine.memory.pend(1, "やあ", "やあ♪")
        for left in (True, True, False):
            await engine.learn(1)
            assert (engine.memory.question(1) is not None) is left
        assert len(models.calls) == 3
        await engine.learn(1)  # 調べる発言が無ければ、モデルを呼ばない
        engine.memory.pend(1, "やあ", "やあ♪")
        settings.daily_budget_usd = 0.000001
        await engine.learn(1)  # 費用の上限に達していても、呼ばずに残しておく
        assert len(models.calls) == 3 and engine.memory.question(1) is not None
        await engine.close()

    asyncio.run(run())


def test_memory_command(settings, tmp_path):
    async def run():
        engine = FakeEngine()
        engine.memory = MemoryStore(tmp_path / "memory.sqlite3")
        bot, _ = make_bot(settings, engine)
        cmd = bot.tree.get_command(names.ELF["name"]).get_command(names.MEMORY["name"])
        i = FakeInteraction(1)
        await cmd.callback(i)
        assert i.sent == [NO_MEMORY_MESSAGE] and i.ephemeral

        adds = [{"text": f"記憶{n}" + "あ" * 80} for n in range(1, 31)]
        engine.memory.apply(1, {"add": adds, "update": [], "delete": []})
        i = FakeInteraction(1)
        views = []
        send = i.response.send_message

        async def first(text, **kw):
            views.append(kw["view"])
            await send(text, **kw)

        i.response.send_message = first
        await cmd.callback(i)
        assert len(i.sent) > 1 and all(len(t) <= 2000 for t in i.sent)
        assert "記憶1あ" in i.sent[0] and "記憶30あ" in i.sent[-1]
        assert [len(m.options) for m in views[0].children] == [25, 5]

        target = engine.memory.items(1)[2]
        pick = FakeInteraction(1)
        await views[0].chosen(pick, target.id)
        assert "記憶3あ" in pick.sent[0] and len(engine.memory.items(1)) == 30
        await pick.view.no.callback(FakeInteraction(1))
        assert len(engine.memory.items(1)) == 30
        await views[0].chosen(pick, target.id)
        await pick.view.yes.callback(FakeInteraction(1))
        assert target.id not in [m.id for m in engine.memory.items(1)]

    asyncio.run(run())


def test_only_the_chosen_thread(settings):
    async def run():
        settings.only_channel_ids = "20"
        settings.channel_ids = "10"
        engine = FakeEngine()
        bot, me = make_bot(settings, engine)
        mine = SimpleNamespace(author=SimpleNamespace(id=999), content="やあ")
        for kw in (
            {"guild": False},
            {"channel_id": 10, "mentions": [me]},  # 親のチャンネル
            {"channel_id": 21, "parent_id": 10, "mentions": [me]},  # 隣のスレッド
            {"channel_id": 30, "reply_to": mine},
        ):
            msg, replies, _ = make_message("エリ、おはよう", **kw)
            await bot.on_message(msg)
            assert replies == [] and engine.calls == [] and engine.judged == []
        assert bot.rooms == {}

        for text in ("エリ、おはよう", "夜ごはん何がいいかな？"):
            msg, replies, _ = make_message(text, channel_id=20, parent_id=10)
            await bot.on_message(msg)
            assert len(replies) == 1
            bot.rooms[20].interrupted()  # 続きの発言とみなさず、判定させる
        assert len(engine.judged) == 1
        assert engine.said == (1, "夜ごはん何がいいかな？")

        other, _, _ = make_message("<@999> やあ", channel_id=20, mentions=[me], bot=True)
        await bot.on_message(other)
        assert engine.said[0] is None  # ほかの bot の発言は覚えない

    asyncio.run(run())
