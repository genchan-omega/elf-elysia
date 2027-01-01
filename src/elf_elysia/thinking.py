"""メッセージの内容から、モデルの思考の量（thinking level）を決める。

判定のためにモデルを追加で呼ぶと、返事が遅くなり無料枠も減るため、手元の規則だけで決める。

| 内容 | 思考の量 |
| --- | --- |
| 短いあいさつ・相づち（15文字以下で質問でない） | minimal |
| ふつうの雑談、短い調べ物の頼み | low |
| 画像・音声などの添付、相談ごと、やや長い質問 | medium |
| 計算・コード・理由や仕組みの説明・比較・計画、200文字以上の長文 | high |

モデルによって受け付ける値が違う（2026-12-04 に実際の API で確認）。
- gemini-3.5-flash-lite / gemini-3.1-flash-lite: minimal, low, medium, high（xhigh は 400 エラー）
- gemini-4-hydrogen: low, medium, high, xhigh（公式のモデルページによる。minimal は無い）
- muse-ember-1.1: minimal, low, medium, high, max（2026-12-23 に実際の API で確認。指定しないと max になる）
受け付けない値は、近い値に寄せる。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LEVELS = ("minimal", "low", "medium", "high", "xhigh")

# モデル名の先頭が一致したら、その一覧の値だけを使う。一覧に無いモデルは、そのまま送る
SUPPORTED: dict[str, tuple[str, ...]] = {
    "gemini-3.5-flash-lite": ("minimal", "low", "medium", "high"),
    "gemini-3.1-flash-lite": ("minimal", "low", "medium", "high"),
    "gemini-4-hydrogen": ("low", "medium", "high", "xhigh"),
    # Meta の Muse。max もあるが、会話には長すぎるので使わない
    "muse-": ("minimal", "low", "medium", "high"),
}

_HIGH_WORDS = (
    "計算",
    "証明",
    "解いて",
    "解き方",
    "コード",
    "プログラム",
    "バグ",
    "エラー",
    "比較",
    "違い",
    "理由",
    "なぜ",
    "どうして",
    "仕組み",
    "原理",
    "計画",
    "手順",
    "やり方",
    "説明して",
    "まとめて",
    "要約",
    "翻訳",
)
_MEDIUM_WORDS = (
    "相談",
    "どうしたら",
    "どうすれば",
    "どう思う",
    "悩",
    "おすすめ",
    "アドバイス",
    "教えて",
    "選ぶ",
    "迷って",
)
# 短くても、ネット検索を使えるように minimal にしない語
_SEARCH_WORDS = ("調べ", "検索", "ググ", "最新", "ニュース", "天気", "値段", "価格", "発売")
_MATH = re.compile(r"\d\s*[+\-×x*/÷^=]\s*\d|[√∫∑]")
_QUESTION = re.compile(r"[?？]|(かな|かしら|ですか|ますか|の\?|なに|何|どこ|いつ|だれ|誰)")


@dataclass(frozen=True)
class Decision:
    level: str
    reason: str


def _body(text: str) -> str:
    """bot が付けた見出し（[発言者: …] など）を除いた、本人の発言だけ。"""
    lines = [ln for ln in text.splitlines() if not ln.startswith("[")]
    return "\n".join(lines).strip()


def choose(text: str, has_media: bool) -> Decision:
    body = _body(text)
    n = len(body)
    if "```" in body or _MATH.search(body):
        return Decision("high", "コードか数式")
    if n >= 200:
        return Decision("high", f"長文（{n}文字）")
    hit = next((w for w in _HIGH_WORDS if w in body), None)
    if hit:
        return Decision("high", f"「{hit}」")
    if has_media:
        return Decision("medium", "添付あり")
    hit = next((w for w in _MEDIUM_WORDS if w in body), None)
    if hit:
        return Decision("medium", f"「{hit}」")
    is_question = bool(_QUESTION.search(body))
    if is_question and n >= 40:
        return Decision("medium", "やや長い質問")
    if any(w in body for w in _SEARCH_WORDS):
        return Decision("low", "調べ物")
    if n <= 15 and not is_question:
        # 「これに答えて」のような短い返信では、返信先の内容に答えるので minimal にしない
        if "[返信先の発言" in text:
            return Decision("low", "返信先あり")
        return Decision("minimal", "短い発言")
    return Decision("low", "雑談")


def cap(level: str, maximum: str) -> str:
    """上限（ELF_THINKING_MAX）を超えないようにする。"""
    if maximum not in LEVELS:
        return level
    return LEVELS[min(LEVELS.index(level), LEVELS.index(maximum))]


def for_model(level: str, model: str) -> str:
    """モデルが受け付ける値に寄せる。受け付けない値は、近い値（同じ距離なら小さい方）にする。"""
    supported = next((v for k, v in SUPPORTED.items() if model.startswith(k)), None)
    if not supported or level in supported or level not in LEVELS:
        return level
    i = LEVELS.index(level)
    return min(supported, key=lambda v: (abs(LEVELS.index(v) - i), LEVELS.index(v)))
