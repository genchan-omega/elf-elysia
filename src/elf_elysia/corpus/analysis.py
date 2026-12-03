"""話し言葉の頻度解析。

数えるもの:
- 文末表現（語尾）           例: 「よ」「わ」「かしら」「ましょう」
- 一人称・相手の呼び方
- 文頭に出る語（感動詞など）  例: 「ふふっ」「あら」
- 記号の使用頻度             例: 「♪」「〜」「…」
- 文の長さ
- 一般的な話し言葉と比べて多い文字n-gram（log-odds比、Monroe et al. 2008 の
  informative Dirichlet prior 付き z 値）。比較対象には、話者判定で「対象外」に
  なった区間（実況者の声など）を使う。

fugashi（MeCab + UniDic）があれば形態素単位で語尾を切り出し、無ければ文字列の規則で近似する。
"""

from __future__ import annotations

import math
import re
import statistics
import unicodedata
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Protocol

FIRST_PERSON = ["わたくし", "私", "わたし", "あたし", "僕", "ボク", "ぼく", "俺", "オレ", "うち"]
SECOND_PERSON = ["あなた", "あんた", "君", "きみ", "キミ", "お前", "おまえ", "貴方", "貴女"]
SYMBOLS = ["♪", "〜", "…", "！", "？", "♡", "☆", "ー"]
TRAILING = "。．.！？!?♪♡☆〜…」』）)、, ー"

_SENT_SPLIT = re.compile(r"(?<=[。！？!?♪])|\n+")
_OPENER_FALLBACK = re.compile(
    r"^(うふふ+っ?|ふふ+っ?|あはは+|えへへ+|あら+|ねえ|ねぇ|もう|えっと|ほら|まあ|まぁ|へえ|へぇ|"
    r"ふーん|うーん|あっ|あれ|さあ|さぁ|はい|うん|ええ|おや|やだ)"
)


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    # NFKC で半角になった記号を、数えやすい全角に戻す
    text = text.replace("~", "〜").replace("～", "〜")
    text = re.sub(r"\.{3,}|・{3,}|‥+", "…", text)
    text = text.replace("!", "！").replace("?", "？")
    text = re.sub(r"[ \t　]+", " ", text)
    return text.strip()


def split_sentences(text: str) -> list[str]:
    parts = [p.strip() for p in _SENT_SPLIT.split(normalize_text(text))]
    return [p for p in parts if p and any(ch.isalnum() for ch in p)]


def strip_trailing(sentence: str) -> str:
    return sentence.rstrip(TRAILING)


class Tokenizer(Protocol):
    name: str

    def ending(self, core: str) -> str | None: ...

    def opener(self, sentence: str) -> str | None: ...


class SimpleTokenizer:
    """形態素解析器なしで動く近似。

    語尾は、既知の文末表現（終助詞・助動詞の代表的なもの）を末尾から最大3回まで
    最長一致で取り除き、取り除いた部分をつなげたものとする。例: 「面白いわね」→「わね」。
    既知の表現で終わらない文は数えない。
    """

    name = "simple"
    KNOWN_ENDINGS = sorted(
        [
            "ましょう",
            "でしょう",
            "でしょ",
            "かしら",
            "じゃない",
            "ません",
            "ました",
            "ます",
            "です",
            "だった",
            "った",
            "だ",
            "よ",
            "ね",
            "わ",
            "の",
            "な",
            "か",
            "ぞ",
            "ぜ",
            "さ",
            "もん",
            "って",
            "けど",
            "から",
            "かな",
            "ない",
            "たい",
            "てね",
            "てよ",
            "なさい",
            "ちゃう",
            "ちゃった",
            "ー",
        ],
        key=len,
        reverse=True,
    )

    def ending(self, core: str) -> str | None:
        rest = core
        parts: list[str] = []
        for _ in range(3):
            for form in self.KNOWN_ENDINGS:
                if rest.endswith(form) and len(rest) > len(form):
                    parts.append(form)
                    rest = rest[: -len(form)]
                    break
            else:
                break
        if not parts:
            return None
        return "".join(reversed(parts)).lstrip("ー") or None

    def opener(self, sentence: str) -> str | None:
        m = _OPENER_FALLBACK.match(normalize_text(sentence))
        return m.group(1) if m else None


class FugashiTokenizer:
    """MeCab + UniDic。語尾は末尾に連続する助詞・助動詞（最大3語）とする。"""

    name = "fugashi"
    _FUNCTION_POS = {"助詞", "助動詞"}

    def __init__(self) -> None:
        import fugashi

        self._tagger = fugashi.Tagger()

    def _tokens(self, text: str) -> list[tuple[str, str]]:
        return [(w.surface, w.feature.pos1) for w in self._tagger(text)]

    def ending(self, core: str) -> str | None:
        toks = self._tokens(core)
        if not toks:
            return None
        tail: list[str] = []
        for surface, pos in reversed(toks):
            if pos in self._FUNCTION_POS and len(tail) < 3:
                tail.append(surface)
            else:
                break
        if tail:
            return "".join(reversed(tail))
        surface, pos = toks[-1]
        if pos == "名詞":
            return "(名詞で終わる)"
        if pos == "動詞":
            return "(動詞の言い切り)"
        if pos == "形容詞":
            return "(形容詞の言い切り)"
        if pos == "形状詞":
            return "(形容動詞の語幹で終わる)"
        return None

    def opener(self, sentence: str) -> str | None:
        toks = self._tokens(normalize_text(sentence))
        if not toks:
            return None
        surface, pos = toks[0]
        if pos == "感動詞":
            # 「ふふっ」のように促音が続く場合は含める
            if len(toks) > 1 and toks[1][0] in ("っ", "ッ"):
                return surface + toks[1][0]
            return surface
        m = _OPENER_FALLBACK.match(normalize_text(sentence))
        return m.group(1) if m else None


def get_tokenizer(prefer: str = "auto") -> Tokenizer:
    if prefer in ("auto", "fugashi"):
        try:
            return FugashiTokenizer()
        except Exception:
            if prefer == "fugashi":
                raise
    return SimpleTokenizer()


def _ranked(counter: Counter[str], total: int, limit: int) -> list[dict[str, Any]]:
    return [
        {"form": form, "count": c, "ratio": round(c / total, 4) if total else None}
        for form, c in counter.most_common(limit)
    ]


def char_ngrams(text: str, n_min: int = 2, n_max: int = 4) -> Iterable[str]:
    text = normalize_text(text)
    for n in range(n_min, n_max + 1):
        for i in range(len(text) - n + 1):
            g = text[i : i + n]
            if " " in g or not any(ch.isalnum() for ch in g):
                continue
            yield g


def log_odds_z(
    target: Counter[str], baseline: Counter[str], alpha0: float = 1000.0
) -> dict[str, float]:
    """informative Dirichlet prior 付きの log-odds 比の z 値。正の値ほど target に多い。"""
    combined = target + baseline
    total_combined = sum(combined.values()) or 1
    n_t = sum(target.values())
    n_b = sum(baseline.values())
    z: dict[str, float] = {}
    for w, c_all in combined.items():
        a_w = alpha0 * c_all / total_combined
        y_t = target.get(w, 0)
        y_b = baseline.get(w, 0)
        lt = math.log((y_t + a_w) / (n_t + alpha0 - y_t - a_w))
        lb = math.log((y_b + a_w) / (n_b + alpha0 - y_b - a_w))
        var = 1.0 / (y_t + a_w) + 1.0 / (y_b + a_w)
        z[w] = (lt - lb) / math.sqrt(var)
    return z


def analyze(
    target_lines: list[str],
    baseline_lines: list[str] | None = None,
    tokenizer: Tokenizer | None = None,
    min_ngram_count: int = 3,
) -> dict[str, Any]:
    tok = tokenizer or get_tokenizer()
    sentences = [s for line in target_lines for s in split_sentences(line)]
    endings: Counter[str] = Counter()
    openers: Counter[str] = Counter()
    symbols: Counter[str] = Counter()
    lengths: list[int] = []
    for s in sentences:
        core = strip_trailing(s)
        e = tok.ending(core) if core else None
        if e:
            endings[e] += 1
        o = tok.opener(s)
        if o:
            openers[o] += 1
        for sym in SYMBOLS:
            symbols[sym] += s.count(sym)
        lengths.append(len(s))

    joined = "\n".join(normalize_text(x) for x in target_lines)
    fp = Counter({w: joined.count(w) for w in FIRST_PERSON})
    fp = Counter({k: v for k, v in fp.items() if v})
    sp = Counter({w: joined.count(w) for w in SECOND_PERSON})
    sp = Counter({k: v for k, v in sp.items() if v})

    n_sent = len(sentences)
    report: dict[str, Any] = {
        "generated_at": datetime.now(UTC).isoformat(),
        "tokenizer": tok.name,
        "n_lines": len(target_lines),
        "n_sentences": n_sent,
        "sentence_endings": _ranked(endings, n_sent, 30),
        "sentence_openers": _ranked(openers, n_sent, 15),
        "first_person": _ranked(fp, sum(fp.values()), 5),
        "second_person": _ranked(sp, sum(sp.values()), 5),
        "symbols_per_sentence": {
            k: round(v / n_sent, 3) for k, v in symbols.most_common() if v and n_sent
        },
        "sentence_length": {
            "mean": round(statistics.fmean(lengths), 2) if lengths else None,
            "median": statistics.median(lengths) if lengths else None,
        },
        "baseline_lines": len(baseline_lines or []),
        "distinctive_ngrams": [],
    }

    if baseline_lines:
        t_counts = Counter(char_ngrams("\n".join(target_lines)))
        b_counts = Counter(char_ngrams("\n".join(baseline_lines)))
        z = log_odds_z(t_counts, b_counts)
        ranked = sorted(
            (w for w in z if t_counts.get(w, 0) >= min_ngram_count),
            key=lambda w: z[w],
            reverse=True,
        )
        picked: list[str] = []
        for w in ranked:
            # 長いn-gramに含まれる短いものは、z値が近ければ省く（重複を減らす）
            if any(w in p and z[p] >= z[w] * 0.8 for p in picked):
                continue
            picked.append(w)
            if len(picked) >= 40:
                break
        report["distinctive_ngrams"] = [
            {"ngram": w, "z": round(z[w], 3), "count": t_counts[w]} for w in picked
        ]
    return report
