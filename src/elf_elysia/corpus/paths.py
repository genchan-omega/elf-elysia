"""収集データの置き場所。全て data_dir/corpus 以下にまとめる。"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CorpusPaths:
    data_dir: Path

    @property
    def root(self) -> Path:
        return self.data_dir / "corpus"

    @property
    def raw(self) -> Path:  # 取得した元の音声・動画
        return self.root / "raw"

    @property
    def vocals(self) -> Path:  # 声だけに分離した音声
        return self.root / "vocals"

    @property
    def transcripts(self) -> Path:  # 文字起こし（区間ごと）
        return self.root / "transcripts"

    @property
    def labeled(self) -> Path:  # 話者判定済みの区間
        return self.root / "labeled"

    @property
    def lines(self) -> Path:  # 手作業で集めた台詞
        return self.root / "lines"

    @property
    def reference(self) -> Path:  # 話者判定に使う、対象キャラの声だけの短い音声
        return self.root / "reference"

    @property
    def manifest(self) -> Path:
        return self.root / "manifest.jsonl"

    @property
    def download_archive(self) -> Path:
        return self.root / "yt-dlp-archive.txt"

    @property
    def style(self) -> Path:
        return self.data_dir / "style"

    def ensure(self) -> None:
        for p in (
            self.raw,
            self.vocals,
            self.transcripts,
            self.labeled,
            self.lines,
            self.reference,
            self.style,
        ):
            p.mkdir(parents=True, exist_ok=True)


AUDIO_EXTS = {".m4a", ".mp3", ".wav", ".flac", ".ogg", ".opus", ".webm", ".mp4", ".mkv", ".aac"}


def iter_audio(directory: Path) -> Iterator[Path]:
    if not directory.exists():
        return
    for p in sorted(directory.rglob("*")):
        if p.is_file() and p.suffix.lower() in AUDIO_EXTS:
            yield p


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    n = 0
    with tmp.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    tmp.replace(path)
    return n


def append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def stem_key(path: Path, base: Path) -> str:
    """base からの相対パスを、ファイル名に使える1つの文字列にする。"""
    rel = path.relative_to(base).with_suffix("")
    return "__".join(rel.parts)
