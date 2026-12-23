"""プロンプトに入れる例文の選定。

方針:
1. 長さ・文字の種類で候補を絞る（短すぎる相づち、長すぎる説明台詞を除く）。
2. 解析で見つかった「特徴的な表現」「よく使う文末」を含むほど高い点を付ける。
3. 似た文ばかりにならないよう、文字3-gramの重なりで多様性を考慮して順に選ぶ
   （Maximal Marginal Relevance）。
"""

from __future__ import annotations

import re
from typing import Any

from elf_elysia.corpus.analysis import normalize_text, split_sentences, strip_trailing
from elf_elysia.corpus.dataset import Line

_JP = re.compile(r"[ぁ-んァ-ン一-龥]")


def _shingles(text: str, n: int = 3) -> set[str]:
    t = normalize_text(text)
    return {t[i : i + n] for i in range(max(len(t) - n + 1, 1))}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def candidate_ok(text: str, min_len: int = 6, max_len: int = 90) -> bool:
    t = normalize_text(text)
    if not (min_len <= len(t) <= max_len):
        return False
    jp = len(_JP.findall(t))
    return jp >= len(t) * 0.5


def score_line(text: str, stats: dict[str, Any]) -> float:
    t = normalize_text(text)
    score = 0.0
    for g in stats.get("distinctive_ngrams") or []:
        if g["ngram"] in t:
            score += max(g["z"], 0.0)
    endings = {e["form"]: e.get("ratio") or 0.0 for e in stats.get("sentence_endings") or []}
    for s in split_sentences(t):
        core = strip_trailing(s)
        for form, ratio in endings.items():
            if not form.startswith("(") and core.endswith(form):
                score += 5.0 * ratio
                break
    # 長い文ほど n-gram を多く含むため、長さで割って公平にする
    return score / (len(t) ** 0.5)


def select_fewshots(
    lines: list[Line], stats: dict[str, Any], n: int = 40, diversity: float = 0.35
) -> list[dict[str, Any]]:
    seen: set[str] = set()
    pool: list[tuple[Line, float, set[str]]] = []
    for line in lines:
        key = normalize_text(line.text)
        if key in seen or not candidate_ok(line.text):
            continue
        seen.add(key)
        pool.append((line, score_line(line.text, stats), _shingles(line.text)))
    if not pool:
        return []
    max_score = max(s for _, s, _ in pool) or 1.0
    chosen: list[tuple[Line, float, set[str]]] = []
    while pool and len(chosen) < n:
        best_i, best_val = 0, -1e9
        for i, (_, s, sh) in enumerate(pool):
            sim = max((jaccard(sh, c[2]) for c in chosen), default=0.0)
            val = (1 - diversity) * (s / max_score) - diversity * sim
            if val > best_val:
                best_i, best_val = i, val
        chosen.append(pool.pop(best_i))
    return [
        {
            "text": line.text,
            "context": line.context,
            "source": line.source,
            "score": round(s, 4),
            "id": line.id,
        }
        for line, s, _ in chosen
    ]
