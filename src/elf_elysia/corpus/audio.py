"""ffmpeg を使った音声の読み込み・切り出し。"""

from __future__ import annotations

import array
import shutil
import subprocess
from pathlib import Path

SAMPLE_RATE = 16_000


def require_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise SystemExit("ffmpeg が見つからない（apt install ffmpeg / brew install ffmpeg）")
    return exe


def load_pcm(path: Path, rate: int = SAMPLE_RATE) -> array.array:
    """任意の音声・動画ファイルを、モノラル float32 の配列として読む。"""
    cmd = [
        require_ffmpeg(),
        "-v",
        "error",
        "-i",
        str(path),
        "-ac",
        "1",
        "-ar",
        str(rate),
        "-f",
        "f32le",
        "-",
    ]
    out = subprocess.run(cmd, check=True, capture_output=True).stdout
    pcm = array.array("f")
    pcm.frombytes(out)
    return pcm


def cut_wav(src: Path, dst: Path, start: float, end: float, rate: int = 44_100) -> None:
    """src の start〜end 秒を、モノラル 16bit wav として dst に書き出す。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        require_ffmpeg(),
        "-v",
        "error",
        "-y",
        "-ss",
        f"{start:.3f}",
        "-to",
        f"{end:.3f}",
        "-i",
        str(src),
        "-ac",
        "1",
        "-ar",
        str(rate),
        "-sample_fmt",
        "s16",
        str(dst),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
