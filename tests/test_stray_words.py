import pytest

from elf_elysia.text import find_stray_words


@pytest.mark.parametrize(
    ("reply", "said", "expected"),
    [
        ("試してみて。それ eas と、もうひとつ。", "動画が重い", ["eas"]),
        ("あたしが犯인을見つけるわ。", "動画が重い", ["인을"]),
        ("舰長が喜んでくれるなら。", "ありがとう", ["舰"]),
        ("髙橋さんと艦長、崩壊の話ね。", "ありがとう", []),
        ("Safari で開くと軽いなら、Dia の問題よ。", "動画が重い", []),
        ("まず dia の設定を見て。", "diaが重い", []),  # 相手が使った語
        ("それは `git status` で分かるわ。", "差分を見たい", []),
        ("```\nそれ eas と\n```", "例を見せて", []),
        ("りんごは apple よ。", "りんごって英語で何？", []),
    ],
)
def test_find_stray_words(reply, said, expected):
    assert find_stray_words(reply, said) == expected
