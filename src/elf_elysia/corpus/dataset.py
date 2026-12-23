"""解析・例文選定・学習データ書き出しの入力となる台詞の収集。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from elf_elysia.corpus.audio import cut_wav
from elf_elysia.corpus.paths import CorpusPaths, append_jsonl, read_jsonl, write_jsonl

log = logging.getLogger(__name__)

# 文字起こしの信頼度がこれより低い区間は使わない（faster-whisper の avg_logprob）
MIN_AVG_LOGPROB = -0.8
MAX_NO_SPEECH_PROB = 0.5


@dataclass(frozen=True)
class Line:
    text: str
    source: str
    audio: str | None = None
    start: float | None = None
    end: float | None = None
    id: str | None = None
    context: str | None = None  # 直前の相手の言葉（分かる場合だけ）


def _asr_ok(row: dict) -> bool:
    return (
        row.get("avg_logprob", 0.0) >= MIN_AVG_LOGPROB
        and row.get("no_speech_prob", 0.0) <= MAX_NO_SPEECH_PROB
    )


def collect_lines(paths: CorpusPaths) -> tuple[list[Line], list[Line]]:
    """(対象キャラの台詞, 比較用の他の発話) を返す。"""
    target: list[Line] = []
    baseline: list[Line] = []
    for f in sorted(paths.labeled.glob("*.jsonl")):
        for row in read_jsonl(f):
            if not _asr_ok(row):
                continue
            line = Line(
                text=row["text"],
                source=f"asr:{row['key']}",
                audio=row.get("audio"),
                start=row.get("start"),
                end=row.get("end"),
                id=row.get("id"),
            )
            (target if row.get("is_target") else baseline).append(line)
    for f in sorted(paths.lines.glob("*.jsonl")):
        for row in read_jsonl(f):
            text = str(row.get("text", "")).strip()
            if text:
                target.append(
                    Line(
                        text=text,
                        source=str(row.get("source", f.stem)),
                        context=row.get("context"),
                    )
                )
    return target, baseline


def import_lines(paths: CorpusPaths, src: Path, source_name: str) -> int:
    """1行1台詞のテキストファイルを取り込む。既に同じ文があれば追加しない。

    「相手の言葉<タブ>台詞」と書いた行は、相手の言葉も例文に使う。
    """
    out = paths.lines / f"{source_name}.jsonl"
    existing = {r["text"] for r in read_jsonl(out)}
    added = 0
    for raw in src.read_text(encoding="utf-8").splitlines():
        context, _, text = (part.strip() for part in raw.rpartition("\t"))
        if not text or raw.lstrip().startswith("#") or text in existing:
            continue
        row = {"text": text, "source": source_name}
        if context:
            row["context"] = context
        append_jsonl(out, row)
        existing.add(text)
        added += 1
    return added


def export_tts_dataset(
    paths: CorpusPaths,
    out_dir: Path,
    speaker: str = "elf_elysia",
    min_sec: float = 1.0,
    max_sec: float = 12.0,
) -> int:
    """対象キャラの区間を wav に切り出し、esd.list（path|speaker|JP|text）を書く。

    esd.list の形式は Style-Bert-VITS2 と GPT-SoVITS の学習データ準備で共通に使える。
    """
    target, _ = collect_lines(paths)
    wav_dir = out_dir / "wavs"
    wav_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    meta = []
    for line in target:
        if line.audio is None or line.start is None or line.end is None or line.id is None:
            continue
        dur = line.end - line.start
        if not (min_sec <= dur <= max_sec):
            continue
        name = line.id.replace(":", "_").replace("/", "_") + ".wav"
        dst = wav_dir / name
        if not dst.exists():
            try:
                # 前後を少し広げて、語頭・語尾が切れないようにする
                cut_wav(Path(line.audio), dst, max(line.start - 0.05, 0), line.end + 0.1)
            except Exception:
                log.exception("切り出しに失敗: %s", line.id)
                continue
        rows.append(f"{name}|{speaker}|JP|{line.text}")
        meta.append({"wav": name, "text": line.text, "id": line.id, "duration": round(dur, 3)})
    (out_dir / "esd.list").write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
    write_jsonl(out_dir / "meta.jsonl", meta)
    total = sum(m["duration"] for m in meta)
    log.info("学習データ: %d 区間、合計 %.1f 分", len(meta), total / 60)
    return len(meta)
