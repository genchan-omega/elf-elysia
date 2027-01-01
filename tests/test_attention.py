"""会話の流れを見て参加するかを決める部分（偽の Discord メッセージと偽のモデルで動かす）。"""

import asyncio
from types import SimpleNamespace

import pytest
from test_bot import FakeAttachment, FakeEngine, make_bot, make_message, replied_message

from elf_elysia.bot.attention import (
    BOT_NOTE,
    CALLED_NOTE,
    HEARD_NOTE,
    KEEP_LINES,
    MAX_BOT_TURNS,
    TALK_SECONDS,
    Room,
    called_by_name,
    wants_to_join,
)
from elf_elysia.engine import ChatEngine
from elf_elysia.persona import PersonaStore
from elf_elysia.usage import Prices, UsageStore

ME = 999
YACHIYO = {"author_id": 50, "bot": True, "name": "ヤチヨ"}


@pytest.fixture
def talk(settings):
    settings.channel_ids = "555"
    return settings


async def say(client, text, **kw):
    msg, replies, _ = make_message(text, **kw)
    await client.on_message(msg)
    return replies


def test_called_by_name():
    for text in ("エリ、起きてる？", "ねえエリちゃん", "妖精エリって何？", "これエリに聞いて"):
        assert called_by_name(text), text
    for text in ("SQLのクエリが遅い", "エリアを選ぶ", "エリートだね", "エリシアの話", "アメリカ"):
        assert not called_by_name(text), text


def test_wants_to_join():
    assert all(wants_to_join(x) for x in ("はい", " はい。\n", "「はい」"))
    assert not any(wants_to_join(x) for x in ("いいえ", "", "わからない"))


def test_direct_messages_skip_the_judge(talk):
    """メンション・エリへの返信・名前・DM は、判定を呼ばずに必ず返事をする。"""

    async def run():
        engine = FakeEngine()
        engine.answer = "いいえ"
        bot, me = make_bot(talk, engine)
        assert await say(bot, "<@999> やあ", mentions=[me])
        assert await say(bot, "続き", reply_to=replied_message(ME))
        assert await say(bot, "エリ、おはよう")
        assert await say(bot, "やあ", guild=False, channel_id=1)
        assert engine.judged == []

    asyncio.run(run())


def test_judge_decides_and_heard_lines_are_told_once(talk):
    async def run():
        engine = FakeEngine()
        bot, _ = make_bot(talk, engine)
        engine.answer = "いいえ"
        assert await say(bot, "あとで\n牛乳を買う") == []
        assert await say(bot, "今日は晴れだよ〜", **YACHIYO) == []  # bot の発言は聞くだけ
        assert len(engine.judged) == 1 and engine.calls == []

        engine.answer = "はい"
        assert await say(bot, "散歩に行こうかな、どう思う？")
        past, last = engine.judged[-1].split("## 最後の発言\n")
        assert "（0分前）ゆーざ: あとで 牛乳を買う" in past
        assert "ヤチヨ（bot）: 今日は晴れだよ〜" in past
        assert last == "ゆーざ: 散歩に行こうかな、どう思う？"
        body = engine.calls[0][1][0]
        assert HEARD_NOTE in body and "[ゆーざ: あとで 牛乳を買う]" in body
        assert body.endswith("\n散歩に行こうかな、どう思う？")

        # 一度渡した発言は、次の返事では繰り返さない。自分の発言は判定にだけ使う
        await say(bot, "ふふっ、いいわね", author_id=ME, bot=True, name="妖精エリ")
        bot.rooms[555].interrupted()  # 判定に戻す
        assert await say(bot, "じゃあ行ってくる")
        assert "エリ: ふふっ、いいわね" in engine.judged[-1]
        assert HEARD_NOTE not in engine.calls[1][1][0]

    asyncio.run(run())


def test_others_conversation_is_ignored_without_judge(talk):
    async def run():
        engine = FakeEngine()
        bot, _ = make_bot(talk, engine)
        other = SimpleNamespace(id=50)
        assert await say(bot, "<@50> 明日の予定は？", mentions=[other]) == []
        assert await say(bot, "それな", reply_to=replied_message(50)) == []
        assert await say(bot, "ひとりごと", channel_id=777) == []  # 会話用でないチャンネル
        assert engine.judged == [] and list(bot.rooms) == [555]

    asyncio.run(run())


def test_stays_quiet_when_judge_fails(talk):
    async def run():
        engine = FakeEngine()
        bot, _ = make_bot(talk, engine)
        for answer in (TimeoutError(), RuntimeError("503"), ""):
            engine.answer = answer
            assert await say(bot, "うーん") == []
        engine.answer = None  # 判定に対応しない会話エンジンでは、これまでどおり返事をする
        assert await say(bot, "うーん")

    asyncio.run(run())


def test_join_by_context_can_be_turned_off(talk):
    async def run():
        talk.join_by_context = False
        engine = FakeEngine()
        bot, _ = make_bot(talk, engine)
        assert await say(bot, "ただいま") and engine.judged == []

    asyncio.run(run())


def test_other_bots_need_a_mention_and_are_limited(talk):
    async def run():
        engine = FakeEngine()
        bot, me = make_bot(talk, engine)
        for _ in range(MAX_BOT_TURNS):
            assert await say(bot, "<@999> 元気？", mentions=[me], **YACHIYO)
        body = engine.calls[0][1][0]
        assert BOT_NOTE in body and "呼び方: ヤチヨ" in body
        assert await say(bot, "<@999> それでね", mentions=[me], **YACHIYO) == []
        engine.answer = "いいえ"
        await say(bot, "仲いいな")  # 人が話すと、また返事をする
        assert await say(bot, "<@999> だよね", mentions=[me], **YACHIYO)
        # メンションなしの呼びかけと、会話用でないチャンネルでは返事をしない
        assert await say(bot, "エリちゃん、やっほ〜", **YACHIYO) == []
        assert await say(bot, "<@999> やあ", mentions=[me], channel_id=777, **YACHIYO) == []

    asyncio.run(run())


def test_strangers_and_muted_time_are_not_remembered(talk):
    async def run():
        talk.allowed_user_ids = "1"
        talk.__dict__.pop("allowed_users", None)
        engine = FakeEngine()
        bot, _ = make_bot(talk, engine)
        assert await say(bot, "知らない人だよ", author_id=7) == []
        bot.set_muted(True)
        assert await say(bot, "黙っている間の話") == []
        assert engine.judged == []
        bot.set_muted(False)
        await say(bot, "いい天気", attachments=[FakeAttachment("a.png", "image/png", b"x")])
        assert "（なし）" in engine.judged[0]
        assert "いい天気 [添付: a.png]" in engine.judged[0]

        # 判定している間に黙らせたら、返事を作らない
        before = len(engine.calls)
        bot.rooms[555].interrupted()

        async def judge(instruction, body):
            bot.set_muted(True)
            return "はい"

        engine.judge = judge
        assert await say(bot, "ねえねえ") == [] and len(engine.calls) == before

    asyncio.run(run())


def test_room_keeps_recent_short_lines():
    room = Room()
    for i in range(KEEP_LINES + 5):
        last = room.hear("a", f"{i}" + "あ" * 500)
    assert len(room.lines) == KEEP_LINES and len(last.text) <= 201


def test_engine_judge_uses_small_prompt_and_counts_cost(settings):
    async def run():
        calls = []

        class Factory:
            async def generate(self, turns, instruction, level):
                calls.append((turns, instruction, level))
                meta = SimpleNamespace(prompt_token_count=1000, candidates_token_count=10)
                return SimpleNamespace(text="はい\n", usage_metadata=meta)

        persona = PersonaStore(settings.persona_path, settings.resolved_style_dir, 5)
        usage = UsageStore(settings.state_db, Prices(1.0, 10.0))
        engine = ChatEngine(settings, persona, usage, factory=Factory())
        assert await engine.judge("指示", "本文") == "はい"
        assert calls == [([("user", ["本文"])], "指示", "low")]
        assert usage.get().calls == 1 and usage.get().prompt_tokens == 1000

        usage.record(prompt=5_000_000, cached=0, output=0)  # 上限に達したら、判定も呼ばない
        assert await engine.judge("指示", "本文") == "" and len(calls) == 1

        async def plain(conversation_id, system_prompt, resume):
            raise AssertionError

        assert await ChatEngine(settings, persona, usage, factory=plain).judge("a", "b") is None

    asyncio.run(run())


def test_judge_request_through_meta(settings):
    """実際に使う MetaFactory で、検索も人格も付けずに送る。"""
    from test_meta_backend import make

    async def run():
        factory, fake = make(settings)
        fake.replies = ["いいえ"]
        persona = PersonaStore(settings.persona_path, settings.resolved_style_dir, 5)
        usage = UsageStore(settings.state_db, Prices(1.0, 10.0))
        engine = ChatEngine(settings, persona, usage, factory=factory)
        assert await engine.judge("指示", "本文") == "いいえ"
        call = fake.calls[0]
        assert call["messages"] == [
            {"role": "system", "content": "指示"},
            {"role": "user", "content": "本文"},
        ]
        assert call["reasoning_effort"] == "low"

    asyncio.run(run())


URL = "https://example.com/page"


def test_mention_alone_answers_the_previous_message(talk):
    """メンションだけでも必ず返事をする。直前の発言があれば、その本文と添付に答える。"""

    async def run():
        engine = FakeEngine()
        engine.answer = "いいえ"
        bot, me = make_bot(talk, engine)
        assert await say(bot, "<@999>", mentions=[me])  # 直前の発言が無い
        assert engine.calls[-1][1][0].endswith(CALLED_NOTE)
        bot.rooms.clear()

        picture = FakeAttachment("a.png", "image/png", b"x")
        assert await say(bot, "この絵を見て", attachments=[picture]) == []
        assert await say(bot, "<@999>", mentions=[me])
        body, image = engine.calls[-1][1]
        assert body.endswith("\nこの絵を見て") and image.mime_type == "image/png"
        assert CALLED_NOTE not in body and HEARD_NOTE not in body
        assert engine.said == (1, "この絵を見て")

        # 答え終わった発言には、もう一度答えない。ほかの人の発言は、自分の発言として扱わない
        assert await say(bot, "<@999>", mentions=[me])
        assert engine.calls[-1][1][0].endswith(CALLED_NOTE)
        await say(bot, "別の人の話", author_id=2, name="べつ")
        assert await say(bot, "<@999>", mentions=[me])
        assert engine.calls[-1][1][0].endswith(CALLED_NOTE)
        assert "[べつ: 別の人の話]" in engine.calls[-1][1][0]

        # 会話用でないチャンネルでも返事をする。スタンプだけの発言には反応しない
        assert await say(bot, "<@999>", mentions=[me], channel_id=777)
        assert await say(bot, "") == [] and await say(bot, "", guild=False) == []

    asyncio.run(run())


def test_mention_alone_retries_after_failure(talk):
    async def run():
        engine = FakeEngine(error=RuntimeError("503"))
        engine.answer = "いいえ"
        bot, me = make_bot(talk, engine)
        await say(bot, "宿題を見て")
        await say(bot, "<@999>", mentions=[me])
        engine.error = None
        assert await say(bot, "<@999>", mentions=[me])
        assert engine.calls[-1][1][0].endswith("宿題を見て")

    asyncio.run(run())


def test_mention_during_judge_does_not_answer_twice(talk):
    async def run():
        engine = FakeEngine()
        bot, me = make_bot(talk, engine)
        gate = asyncio.Event()

        async def judge(instruction, body):
            await gate.wait()
            return "はい"

        engine.judge = judge
        first = asyncio.create_task(say(bot, "これ調べて"))
        await asyncio.sleep(0)
        assert await say(bot, "<@999>", mentions=[me])
        gate.set()
        assert await first == [] and len(engine.calls) == 1

    asyncio.run(run())


def test_keeps_talking_without_judge(talk, monkeypatch):
    """エリが返事をした相手の続きの発言には、判定をせずに返事をする。"""

    async def run():
        engine = FakeEngine()
        engine.answer = "いいえ"
        bot, me = make_bot(talk, engine)
        assert await say(bot, "<@999> やあ", mentions=[me])
        await say(bot, "ハーイ", author_id=ME, bot=True, name="妖精エリ")
        assert await say(bot, "リプライが見えない感じ？") and engine.judged == []
        # 自分の発言への返信も、会話の続き。返信の通知は、ほかの人へのメンションとみなさない
        mine = replied_message(1, "さっきの話")
        author = SimpleNamespace(id=1)
        assert await say(bot, "無視しないで", reply_to=mine, mentions=[author])
        assert engine.judged == []

        # ほかの人へのメンションには割り込まない
        assert await say(bot, "<@50> 元気？", mentions=[SimpleNamespace(id=50)]) == []
        # ほかの人が間に話したら、判定に戻る
        await say(bot, "おはよう", **YACHIYO)
        assert await say(bot, "おはよ") == [] and len(engine.judged) == 1

        # 時間が空いたら、判定に戻る
        assert await say(bot, "<@999> やあ", mentions=[me])
        room = bot.rooms[555]
        room._partner_at -= TALK_SECONDS + 1
        assert await say(bot, "眠い") == [] and len(engine.judged) == 2

        # 許可していない人が間に話しても、判定に戻る。その人の発言は送らない
        talk.allowed_user_ids = "1"
        talk.__dict__.pop("allowed_users", None)
        assert await say(bot, "<@999> やあ", mentions=[me])
        await say(bot, "知らない人の話", author_id=7)
        assert await say(bot, "うん") == [] and len(engine.judged) == 3
        quote = replied_message(7, "知らない人の話")
        assert await say(bot, "エリ、これどう？", reply_to=quote) == []
        assert "知らない人の話" not in "".join(engine.judged)

    asyncio.run(run())


def test_screenshot_reply_to_other_bot_then_mentions(talk):
    """ほかの bot の発言（URL 付き）への返信で頼まれたとき、返信先の URL がモデルに届く。"""

    async def run():
        engine = FakeEngine()
        bot, me = make_bot(talk, engine)
        target = replied_message(50, f"{URL} このページ開いて", name="ヤチヨ", bot=True)
        target.mentions = [me]
        target.attachments = [FakeAttachment("a.png", "image/png", b"x")]
        pinged = [SimpleNamespace(id=50)]  # 返信の通知

        assert await say(bot, "概要をまとめて", reply_to=target, mentions=pinged)
        assert f"概要をまとめて（返信先の発言 → ヤチヨ（bot）: {URL}" in engine.judged[0]
        body = engine.calls[0][1][0]
        assert f"[返信先の発言（ヤチヨ（bot））: {URL} このページ開いて [添付: a.png]]" in body
        assert len(engine.calls[0][1]) == 1  # URL を読むために検索を使えるよう、画像は付けない

        # 見守ると決めても、メンションだけで、その発言と返信先を読んで答える
        bot.rooms.clear()
        engine.answer = "いいえ"
        assert await say(bot, "概要をまとめて", reply_to=target, mentions=pinged) == []
        assert await say(bot, "<@999>", mentions=[me])
        body = engine.calls[1][1][0]
        assert URL in body and body.endswith("\n概要をまとめて")

        # エリと関係のない発言への返信には、これまでどおり割り込まない
        bot.rooms.clear()
        before = len(engine.judged)
        assert await say(bot, "それな", reply_to=replied_message(50)) == []
        assert len(engine.judged) == before

    asyncio.run(run())


def test_reply_chain_is_followed(talk):
    """返信先の、そのまた返信先まで Discord から読む。読めなければ、読めた分だけで答える。"""
    import discord

    async def run():
        engine = FakeEngine()
        bot, me = make_bot(talk, engine)

        def ref(mid, channel_id=555):
            return SimpleNamespace(
                resolved=None, cached_message=None, message_id=mid, channel_id=channel_id
            )

        root = replied_message(50, URL, name="ヤチヨ", bot=True, mid=10, reply_to=ref(9))
        fetched = []

        async def fetch_message(mid):
            fetched.append(mid)
            if mid == 10:
                return root
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "deleted")

        middle = replied_message(1, "このサイトを見て", name="ゆーざ", mid=11, reply_to=ref(10))
        msg, replies, channel = make_message("<@999> これに答えて", mentions=[me], reply_to=middle)
        channel.fetch_message = middle.channel.fetch_message = fetch_message
        root.channel.fetch_message = fetch_message
        await bot.on_message(msg)
        assert replies and fetched == [10, 9]
        body = engine.calls[0][1][0]
        older = body.index(f"[返信先より前の発言（ヤチヨ（bot））: {URL}]")
        assert older < body.index("[返信先の発言（ゆーざ）: このサイトを見て]")

        # ほかのチャンネルの発言は読みに行かない
        middle.reference = ref(10, channel_id=12345)
        middle.reference.cached_message = root
        await bot.on_message(msg)
        assert fetched == [10, 9] and URL not in engine.calls[-1][1][0]

        # 返信先の画像も渡す
        photo = replied_message(
            2, "", attachments=[FakeAttachment("b.png", "image/png", b"x")], mid=12
        )
        assert await say(bot, "<@999> これ何？", mentions=[me], reply_to=photo)
        assert engine.calls[-1][1][1].filename == "b.png"

    asyncio.run(run())
