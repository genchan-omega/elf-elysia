from datetime import UTC

from elf_elysia.bot.content import AttachmentInfo, build_header, decide_attachment
from elf_elysia.text import normalize_for_tts, split_message, strip_bot_mention


def test_split_short_message_is_single_chunk():
    assert split_message("こんにちは♪") == ["こんにちは♪"]


def test_split_respects_limit_and_keeps_all_text():
    text = ("あいうえお。" * 50 + "\n") * 10
    chunks = split_message(text, limit=200)
    assert all(len(c) <= 200 for c in chunks)
    assert "".join(c.replace("\n", "") for c in chunks) == text.replace("\n", "")


def test_split_closes_and_reopens_code_fence():
    text = "説明\n```python\n" + "print('x')\n" * 60 + "```\n終わり"
    chunks = split_message(text, limit=300)
    assert len(chunks) > 1
    for c in chunks:
        assert len(c) <= 300
        assert c.count("```") % 2 == 0


def test_split_empty():
    assert split_message("   ") == []


def test_normalize_for_tts_removes_symbols_and_urls():
    out = normalize_for_tts("ふふっ♪ これ見て https://example.com **すごい** <:smile:123>")
    assert "♪" not in out and "http" not in out and "*" not in out and "<:" not in out
    assert out.startswith("ふふっ")


def test_normalize_for_tts_cuts_at_sentence_boundary():
    text = "一文目です。" * 30
    out = normalize_for_tts(text, max_chars=50)
    assert len(out) <= 50 and out.endswith("。")


def test_strip_mention():
    assert strip_bot_mention("<@123> やっほー", 123) == "やっほー"
    assert strip_bot_mention("<@!123>やっほー", 123) == "やっほー"
    assert strip_bot_mention("<@&777> ハーイ♪", 123, role_id=777) == "ハーイ♪"
    assert strip_bot_mention("<@&888> ハーイ", 123, role_id=777) == "<@&888> ハーイ"


def test_attachment_decisions():
    mb = 1024 * 1024
    ok = decide_attachment(AttachmentInfo("a.png", "image/png", 10), 15 * mb)
    assert ok.accepted and ok.kind == "image"
    voice = decide_attachment(AttachmentInfo("voice-message.ogg", None, 10, True), 15 * mb)
    assert voice.accepted and voice.mime_type == "audio/ogg"
    big = decide_attachment(AttachmentInfo("b.mp4", "video/mp4", 20 * mb), 15 * mb)
    assert not big.accepted and "大きすぎる" in (big.reason or "")
    gif = decide_attachment(AttachmentInfo("c.gif", "image/gif", 10), 15 * mb)
    assert not gif.accepted
    param = decide_attachment(AttachmentInfo("d.txt", "text/plain; charset=utf-8", 10), 15 * mb)
    assert param.accepted and param.kind == "document"


def test_header():
    from datetime import datetime

    now = datetime(2026, 12, 9, 5, 5, tzinfo=UTC)  # 日本時間 14:05
    h = build_header("ゆーざ", "あなた", True, ["x は未対応"], now=now)
    assert "[発言者: ゆーざ / 呼び方: あなた / 日時: 2026年12月9日(水) 14:05]" in h
    assert "ボイスメッセージ" in h and "x は未対応" in h
