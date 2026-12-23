"""Discord のメッセージを Antigravity SDK に渡す入力（文字列と添付）に変換する。"""

from __future__ import annotations

import mimetypes
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

# モデルが受け付ける主な形式。ここに無い形式は送らずに理由を伝える
SUPPORTED_PREFIXES = {
    "image/png": "image",
    "image/jpeg": "image",
    "image/webp": "image",
    "image/heic": "image",
    "image/heif": "image",
    "audio/ogg": "audio",  # Discord のボイスメッセージ
    "audio/mpeg": "audio",
    "audio/mp3": "audio",
    "audio/wav": "audio",
    "audio/x-wav": "audio",
    "audio/aac": "audio",
    "audio/flac": "audio",
    "audio/mp4": "audio",
    "audio/x-m4a": "audio",
    "video/mp4": "video",
    "video/webm": "video",
    "video/quicktime": "video",
    "application/pdf": "document",
    "text/plain": "document",
}


# 会話エンジンごとに、上のうち使えない形式
UNSUPPORTED_BY_BACKEND = {"meta": frozenset({"image/heic", "image/heif"})}


@dataclass(frozen=True)
class AttachmentInfo:
    filename: str
    content_type: str | None
    size: int
    is_voice_message: bool = False


@dataclass(frozen=True)
class AttachmentDecision:
    accepted: bool
    kind: str | None
    mime_type: str | None
    reason: str | None = None


def decide_attachment(
    info: AttachmentInfo, max_bytes: int, backend: str = ""
) -> AttachmentDecision:
    mime = (info.content_type or "").split(";")[0].strip().lower()
    if not mime:
        mime = mimetypes.guess_type(info.filename)[0] or ""
    if info.is_voice_message and not mime.startswith("audio/"):
        mime = "audio/ogg"
    kind = SUPPORTED_PREFIXES.get(mime)
    if kind is None or mime in UNSUPPORTED_BY_BACKEND.get(backend, ()):
        return AttachmentDecision(
            False, None, mime or None, f"{info.filename}（{mime or '形式不明'}）は未対応"
        )
    if info.size > max_bytes:
        mb = info.size / 1024 / 1024
        return AttachmentDecision(False, kind, mime, f"{info.filename} は大きすぎる（{mb:.1f}MB）")
    return AttachmentDecision(True, kind, mime)


JST = timezone(timedelta(hours=9))
WEEKDAYS = "月火水木金土日"


def format_now(now: datetime | None = None) -> str:
    """日本時間の今の日時（例: 2026年12月9日(水) 14:05）。"""
    t = (now or datetime.now(JST)).astimezone(JST)
    return f"{t.year}年{t.month}月{t.day}日({WEEKDAYS[t.weekday()]}) {t:%H:%M}"


def build_header(
    author_name: str,
    address: str,
    is_voice: bool,
    notes: list[str],
    now: datetime | None = None,
) -> str:
    lines = [f"[発言者: {author_name} / 呼び方: {address} / 日時: {format_now(now)}]"]
    if is_voice:
        lines.append("[ボイスメッセージ: 添付の音声を聞いて返事をする]")
    for note in notes:
        lines.append(f"[添付の扱い: {note}]")
    return "\n".join(lines)


@dataclass(frozen=True)
class MediaPart:
    """添付ファイル1つ分。会話エンジンの種類（Antigravity / 直接呼ぶ版）に依存しない形で持つ。"""

    data: bytes
    mime_type: str
    filename: str


def to_media_part(data: bytes, mime_type: str, filename: str) -> MediaPart:
    return MediaPart(data, mime_type, filename)
