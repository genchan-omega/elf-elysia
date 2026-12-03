"""文字起こし（faster-whisper）と、BGM・声の分離（demucs）。GPUサーバーで動かす前提。"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from pathlib import Path

from elf_elysia.corpus.paths import CorpusPaths, iter_audio, stem_key, write_jsonl

log = logging.getLogger(__name__)


def source_audio_for(key: str, raw_path: Path, paths: CorpusPaths) -> Path:
    """声を分離済みならその音声を、無ければ元の音声を使う。"""
    vocal = paths.vocals / f"{key}.wav"
    return vocal if vocal.exists() else raw_path


def separate_all(paths: CorpusPaths, model: str = "htdemucs") -> int:
    """demucs で声だけを取り出す。demucs が無ければ何もしない。"""
    if shutil.which("demucs") is None:
        try:
            import demucs  # noqa: F401
        except ImportError:
            log.warning("demucs が無いため分離を飛ばす（pip install demucs で追加できる）")
            return 0
    done = 0
    work = paths.root / "demucs_work"
    for raw in iter_audio(paths.raw):
        key = stem_key(raw, paths.raw)
        dst = paths.vocals / f"{key}.wav"
        if dst.exists():
            continue
        cmd = [
            sys.executable,
            "-m",
            "demucs",
            "--two-stems=vocals",
            "-n",
            model,
            "-o",
            str(work),
            "--filename",
            "{track}/{stem}.{ext}",
            str(raw),
        ]
        log.info("分離中: %s", raw.name)
        subprocess.run(cmd, check=True)
        produced = work / model / raw.stem / "vocals.wav"
        dst.parent.mkdir(parents=True, exist_ok=True)
        produced.replace(dst)
        done += 1
    shutil.rmtree(work, ignore_errors=True)
    return done


def transcribe_all(
    paths: CorpusPaths,
    model_size: str = "large-v3",
    device: str = "auto",
    compute_type: str = "default",
    initial_prompt: str | None = None,
) -> int:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise SystemExit("faster-whisper が必要: uv sync --extra asr") from exc

    model = None
    done = 0
    for raw in iter_audio(paths.raw):
        key = stem_key(raw, paths.raw)
        out = paths.transcripts / f"{key}.jsonl"
        if out.exists():
            continue
        if model is None:
            log.info("Whisper モデル %s を読み込む（device=%s）", model_size, device)
            model = WhisperModel(model_size, device=device, compute_type=compute_type)
        audio = source_audio_for(key, raw, paths)
        log.info("文字起こし中: %s", audio.name)
        segments, _info = model.transcribe(
            str(audio),
            language="ja",
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 400},
            condition_on_previous_text=False,
            # 固有名詞の表記を安定させるための語彙のヒント
            initial_prompt=initial_prompt,
            beam_size=5,
        )
        rows = []
        for i, seg in enumerate(segments):
            text = seg.text.strip()
            if not text:
                continue
            rows.append(
                {
                    "id": f"{key}:{i:05d}",
                    "key": key,
                    "audio": str(audio),
                    "start": round(seg.start, 3),
                    "end": round(seg.end, 3),
                    "text": text,
                    "avg_logprob": round(seg.avg_logprob, 4),
                    "no_speech_prob": round(seg.no_speech_prob, 4),
                }
            )
        write_jsonl(out, rows)
        done += 1
    return done
