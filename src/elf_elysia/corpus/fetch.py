"""音声の取得。config/sources.yaml に書いた取得元を順に処理する。

取得済みのものは yt-dlp の download archive で記録し、2回目以降は取得しない。
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from elf_elysia.config import PROJECT_ROOT
from elf_elysia.corpus.paths import AUDIO_EXTS, CorpusPaths, append_jsonl, iter_audio

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Source:
    id: str
    kind: str  # "ytdlp" | "local"
    url: str | None = None
    path: str | None = None
    match_title: str | None = None
    max_per_run: int = 5
    enabled: bool = True

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Source:
        sid = str(d["id"])
        if not re.fullmatch(r"[A-Za-z0-9_\-]+", sid):
            raise ValueError(f"source id は英数字・_・- のみ: {sid}")
        return cls(
            id=sid,
            kind=str(d.get("kind", "ytdlp")),
            url=d.get("url"),
            path=d.get("path"),
            match_title=d.get("match_title"),
            max_per_run=int(d.get("max_per_run", 5)),
            enabled=bool(d.get("enabled", True)),
        )


def load_sources(path: Path) -> list[Source]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [Source.from_dict(d) for d in data.get("sources") or []]


def fetch_local(src: Source, paths: CorpusPaths) -> int:
    """ローカルの録画フォルダを raw/<id>/ へシンボリックリンクで取り込む（複製しない）。"""
    if not src.path:
        raise ValueError(f"{src.id}: kind=local には path が必要")
    base = Path(os.path.expanduser(src.path))
    if not base.is_absolute():
        base = PROJECT_ROOT / base
    dest_dir = paths.raw / src.id
    dest_dir.mkdir(parents=True, exist_ok=True)
    added = 0
    for f in iter_audio(base):
        link = dest_dir / f.name
        if link.exists() or link.is_symlink():
            continue
        link.symlink_to(f.resolve())
        append_jsonl(
            paths.manifest,
            {
                "source": src.id,
                "file": str(link.relative_to(paths.raw)),
                "origin": str(f),
                "fetched_at": datetime.now(UTC).isoformat(),
            },
        )
        added += 1
    return added


def fetch_ytdlp(src: Source, paths: CorpusPaths) -> int:
    """yt-dlp で音声だけを取得する。取得元の利用規約は利用者が確認する。"""
    try:
        import yt_dlp
    except ImportError as exc:
        raise SystemExit("yt-dlp が必要: uv sync --extra collect") from exc
    if not src.url:
        raise ValueError(f"{src.id}: kind=ytdlp には url が必要")

    dest_dir = paths.raw / src.id
    dest_dir.mkdir(parents=True, exist_ok=True)
    downloaded: list[dict[str, Any]] = []
    title_re = re.compile(src.match_title) if src.match_title else None

    def match_filter(info: dict[str, Any], *, incomplete: bool) -> str | None:
        if title_re and not title_re.search(str(info.get("title", ""))):
            return "タイトルが条件に合わない"
        if info.get("is_live"):
            return "配信中のものは取得しない"
        return None

    def hook(d: dict[str, Any]) -> None:
        if d.get("status") == "finished":
            info = d.get("info_dict") or {}
            downloaded.append(
                {
                    "source": src.id,
                    "file": str(Path(d["filename"]).relative_to(paths.raw)),
                    "origin": info.get("webpage_url"),
                    "title": info.get("title"),
                    "uploader": info.get("uploader"),
                    "duration": info.get("duration"),
                    "fetched_at": datetime.now(UTC).isoformat(),
                }
            )

    opts: dict[str, Any] = {
        "format": "bestaudio/best",
        "outtmpl": str(dest_dir / "%(id)s.%(ext)s"),
        "download_archive": str(paths.download_archive),
        "max_downloads": src.max_per_run,
        "match_filter": match_filter,
        "progress_hooks": [hook],
        "noplaylist": False,
        "ignoreerrors": True,
        "quiet": True,
        "no_warnings": True,
        # 取得元へ負荷をかけないよう間隔を空ける
        "sleep_interval": 5,
        "max_sleep_interval": 15,
        "sleep_interval_requests": 1,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([src.url])
    except yt_dlp.utils.MaxDownloadsReached:
        log.info("%s: 1回あたりの上限 %d 件に達した", src.id, src.max_per_run)
    for row in downloaded:
        if Path(row["file"]).suffix.lower() in AUDIO_EXTS:
            append_jsonl(paths.manifest, row)
    return len(downloaded)


def fetch_all(sources_path: Path, paths: CorpusPaths, only: str | None = None) -> dict[str, int]:
    paths.ensure()
    results: dict[str, int] = {}
    for src in load_sources(sources_path):
        if not src.enabled or (only and src.id != only):
            continue
        try:
            if src.kind == "local":
                results[src.id] = fetch_local(src, paths)
            elif src.kind == "ytdlp":
                results[src.id] = fetch_ytdlp(src, paths)
            else:
                log.warning("%s: 未知の kind=%s", src.id, src.kind)
        except Exception:
            # 1つの取得元の失敗で全体を止めない。結果に -1 を残して終了コードに反映する
            log.exception("%s の取得に失敗した", src.id)
            results[src.id] = -1
    return results
