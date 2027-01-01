"""思考の量の決め方。"""

import pytest

from elf_elysia import thinking

H = "[発言者: ゆーざ / 呼び方: 艦長]\n"


@pytest.mark.parametrize(
    ("text", "media", "level"),
    [
        (H + "おはよう", False, "minimal"),
        (H + "ありがと〜", False, "minimal"),
        (H + "[返信先の発言（ゆーざ）: このサイトを見て]\nこれに答えて", False, "low"),
        (H + "今日は雨だったから家でゲームしてたよ", False, "low"),
        (H + "好きな食べ物は？", False, "low"),
        (H + "これ見て", True, "medium"),
        (H + "最近ちょっと悩んでることがあって", False, "medium"),
        (
            H
            + "週末どこに出かけるのがいいと思う？近場で人が少なくて景色がきれいなところがいいんだけど",
            False,
            "medium",
        ),
        (H + "17×23は？", False, "high"),
        (H + "なぜ空は青いの？", False, "high"),
        (H + "このコードのバグ見つけて\n```py\nprint(1\n```", False, "high"),
        (H + "あ" * 210, False, "high"),
    ],
)
def test_choose(text, media, level):
    assert thinking.choose(text, media).level == level


def test_cap_and_model():
    assert thinking.cap("high", "medium") == "medium"
    assert thinking.cap("low", "medium") == "low"
    assert thinking.cap("high", "") == "high"
    # flash-lite は xhigh を使えない。hydrogen は minimal を使えない
    assert thinking.for_model("xhigh", "gemini-3.5-flash-lite") == "high"
    assert thinking.for_model("minimal", "gemini-4-hydrogen") == "low"
    assert thinking.for_model("medium", "gemini-4-hydrogen") == "medium"
    # 一覧に無いモデルはそのまま
    assert thinking.for_model("minimal", "gemini-9-unknown") == "minimal"
