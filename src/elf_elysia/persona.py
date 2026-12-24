"""キャラクター設定と解析結果から system instructions を組み立てる。

入力:
- config/persona.yaml（手書きの人物像・口調の規則）
- <style_dir>/style_stats.json（elf-corpus analyze の出力。任意）
- <style_dir>/fewshot.jsonl（elf-corpus fewshot の出力。ゲームの台詞。任意）

話し方の例には、ゲームの台詞（fewshot.jsonl）と手書きの例文（persona.yaml）を交互に並べて使う。

ファイルの更新時刻を見て、変わっていれば読み直す（bot の再起動は不要）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from itertools import zip_longest
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class FewShot:
    reply: str
    user: str | None = None
    source: str | None = None


@dataclass(frozen=True)
class Persona:
    name: str
    nickname: str
    source: str
    profile: str
    default_user_address: str
    users: dict[str, dict[str, Any]]
    speech_rules: list[str]
    format_rules: list[str]
    forbidden: list[str]
    fewshot_seed: list[FewShot] = field(default_factory=list)

    @classmethod
    def from_yaml(cls, path: Path) -> Persona:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        seed = [
            FewShot(reply=str(item["reply"]), user=item.get("user"), source="seed")
            for item in data.get("fewshot_seed") or []
        ]
        return cls(
            name=str(data.get("name", "妖精エリ")),
            nickname=str(data.get("nickname", data.get("name", "妖精エリ"))),
            source=str(data.get("source", "")),
            profile=str(data.get("profile", "")).strip(),
            default_user_address=str(data.get("default_user_address", "あなた")),
            users={str(k): v or {} for k, v in (data.get("users") or {}).items()},
            speech_rules=[str(x) for x in data.get("speech_rules") or []],
            format_rules=[str(x) for x in data.get("format_rules") or []],
            forbidden=[str(x) for x in data.get("forbidden") or []],
            fewshot_seed=seed,
        )


def load_fewshots(path: Path, limit: int) -> list[FewShot]:
    """fewshot.jsonl を読む。1行1件、`{"text": ..., "context": ..., "source": ...}`。"""
    if not path.exists() or limit <= 0:
        return []
    shots: list[FewShot] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            log.warning("fewshot.jsonl の不正な行を飛ばした: %s", line[:80])
            continue
        text = str(item.get("text", "")).strip()
        if text:
            shots.append(FewShot(reply=text, user=item.get("context"), source=item.get("source")))
        if len(shots) >= limit:
            break
    return shots


def mix_fewshots(lines: list[FewShot], seed: list[FewShot]) -> list[FewShot]:
    """集めた台詞と persona.yaml の例文を交互に並べる。片方が余ったら、残りを後ろに続ける。

    同じ台詞が両方にあるときは、persona.yaml のほうだけを使う。
    """
    written = {shot.reply for shot in seed}
    lines = [shot for shot in lines if shot.reply not in written]
    mixed: list[FewShot] = []
    for line, own in zip_longest(lines, seed):
        mixed.extend(shot for shot in (line, own) if shot is not None)
    return mixed


def load_style_stats(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        log.warning("style_stats.json を読めなかった: %s", path)
        return None


def _format_ratio_list(items: list[dict[str, Any]], limit: int) -> str:
    parts = []
    for item in items[:limit]:
        ratio = item.get("ratio")
        if ratio is None:
            parts.append(f"「{item['form']}」")
        else:
            parts.append(f"「{item['form']}」{ratio * 100:.0f}%")
    return "、".join(parts)


def render_style_section(stats: dict[str, Any]) -> str:
    """解析結果を、モデルが口調の目安として使える短い文章にする。"""
    lines: list[str] = []
    n = stats.get("n_sentences")
    if n:
        lines.append(
            f"（実際の発話 {n} 文から集計した頻度。割合は目安であり、毎回そろえる必要はない）"
        )
    if stats.get("sentence_endings"):
        lines.append("- よく使う文末: " + _format_ratio_list(stats["sentence_endings"], 12))
    if stats.get("first_person"):
        lines.append("- 一人称: " + _format_ratio_list(stats["first_person"], 3))
    if stats.get("second_person"):
        lines.append("- 相手の呼び方: " + _format_ratio_list(stats["second_person"], 3))
    if stats.get("sentence_openers"):
        lines.append("- 文頭によく出る語: " + _format_ratio_list(stats["sentence_openers"], 8))
    symbols = stats.get("symbols_per_sentence") or {}
    if symbols:
        sym = "、".join(f"「{k}」{v:.2f}回" for k, v in list(symbols.items())[:6])
        lines.append("- 1文あたりの記号の数: " + sym)
    length = stats.get("sentence_length") or {}
    if length.get("median"):
        lines.append(f"- 1文の長さの中央値: {length['median']:.0f}文字")
    if stats.get("distinctive_ngrams"):
        grams = "、".join(f"「{g['ngram']}」" for g in stats["distinctive_ngrams"][:15])
        lines.append("- 一般的な話し言葉と比べて多い表現: " + grams)
    return "\n".join(lines)


def build_system_prompt(
    persona: Persona, stats: dict[str, Any] | None, fewshots: list[FewShot]
) -> str:
    sections: list[str] = []
    sections.append(
        f"あなたは{persona.source}の「{persona.name}」（愛称: {persona.nickname}）として、"
        "Discord で一人のユーザーと日常会話をする。最初から最後までこのキャラクターとして話す。"
    )
    if persona.profile:
        sections.append("## 人物像\n" + persona.profile)
    if persona.speech_rules:
        sections.append("## 口調の規則\n" + "\n".join(f"- {r}" for r in persona.speech_rules))
    if stats:
        rendered = render_style_section(stats)
        if rendered:
            sections.append("## 実際の発話の統計\n" + rendered)
    shots = mix_fewshots(fewshots, persona.fewshot_seed)
    if shots:
        body = []
        for shot in shots:
            if shot.user:
                body.append(f"相手: {shot.user}\n{persona.nickname}: {shot.reply}")
            else:
                body.append(f"{persona.nickname}: {shot.reply}")
        sections.append(
            "## 話し方の例\n以下は口調の参考である。内容や文をそのまま使わず、"
            "語尾・リズム・距離感だけを参考にする。\n\n" + "\n\n".join(body)
        )
    sections.append(
        "## 画像・音声・動画が届いたとき\n"
        "- 画像: 何が写っているかを踏まえて、キャラクターとして感想や返事をする。説明だけで終わらない。\n"
        "- 音声: 話された内容を聞き取り、その内容に返事をする。聞き取れない部分は聞き返す。"
        "文字起こしを求められた場合だけ、聞き取った文をそのまま示す。\n"
        "- 動画・PDF: 要点を把握したうえで、相手が何を求めているかに答える。"
    )
    if persona.format_rules:
        sections.append("## 返事の形式\n" + "\n".join(f"- {r}" for r in persona.format_rules))
    if persona.forbidden:
        sections.append("## してはいけないこと\n" + "\n".join(f"- {r}" for r in persona.forbidden))
    return "\n\n".join(sections).strip() + "\n"


class PersonaStore:
    """persona.yaml と解析結果を読み、変更があれば読み直す。"""

    def __init__(self, persona_path: Path, style_dir: Path, fewshot_limit: int):
        self.persona_path = persona_path
        self.style_dir = style_dir
        self.fewshot_limit = fewshot_limit
        self._signature: tuple[float, ...] | None = None
        self._prompt: str = ""
        self._persona: Persona | None = None

    @property
    def stats_path(self) -> Path:
        return self.style_dir / "style_stats.json"

    @property
    def fewshot_path(self) -> Path:
        return self.style_dir / "fewshot.jsonl"

    def _current_signature(self) -> tuple[float, ...]:
        sig = []
        for p in (self.persona_path, self.stats_path, self.fewshot_path):
            sig.append(p.stat().st_mtime if p.exists() else -1.0)
        return tuple(sig)

    def _reload_if_needed(self) -> None:
        sig = self._current_signature()
        if sig == self._signature and self._persona is not None:
            return
        persona = Persona.from_yaml(self.persona_path)
        stats = load_style_stats(self.stats_path)
        shots = load_fewshots(self.fewshot_path, self.fewshot_limit)
        self._persona = persona
        self._prompt = build_system_prompt(persona, stats, shots)
        self._signature = sig
        log.info(
            "キャラクター設定を読み込んだ（統計: %s、例文: 集めた台詞%d件と人格ファイル%d件）",
            "あり" if stats else "なし",
            len(shots),
            len(persona.fewshot_seed),
        )

    @property
    def persona(self) -> Persona:
        self._reload_if_needed()
        assert self._persona is not None
        return self._persona

    @property
    def system_prompt(self) -> str:
        self._reload_if_needed()
        return self._prompt

    @property
    def prompt_hash(self) -> str:
        return hashlib.sha256(self.system_prompt.encode("utf-8")).hexdigest()[:16]

    def address_for(self, user_id: int) -> str:
        entry = self.persona.users.get(str(user_id)) or {}
        return str(entry.get("address") or self.persona.default_user_address)
