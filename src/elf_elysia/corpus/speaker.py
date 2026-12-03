"""話者判定。対象キャラの声だけを含む参照音声と、各区間の声の特徴量を比べる。

ゲーム実況には、実況者の声・他のキャラの声・BGM が混ざる。ここでは
「参照音声の特徴量の平均」とのコサイン類似度がしきい値以上の区間を、
対象キャラの発話として扱う。しきい値は参照音声と数本の動画で確認してから決める。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from elf_elysia.corpus.audio import SAMPLE_RATE, load_pcm
from elf_elysia.corpus.paths import CorpusPaths, iter_audio, read_jsonl, write_jsonl

log = logging.getLogger(__name__)

MIN_SEGMENT_SEC = 0.8
MAX_SEGMENT_SEC = 15.0


class Embedder(Protocol):
    def embed(self, samples: Sequence[float]) -> list[float]:
        """16kHz モノラルの音声から、話者の特徴量ベクトルを返す。"""
        ...


def normalize(v: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / norm for x in v]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(normalize(a), normalize(b), strict=True))


def centroid(vectors: Sequence[Sequence[float]]) -> list[float]:
    if not vectors:
        raise ValueError("参照ベクトルが無い")
    dim = len(vectors[0])
    acc = [0.0] * dim
    for v in vectors:
        for i, x in enumerate(normalize(v)):
            acc[i] += x
    return normalize(acc)


class SpeechBrainEmbedder:
    """speechbrain の ECAPA-TDNN（VoxCeleb で学習済み）を使う。"""

    def __init__(self, device: str = "cpu"):
        try:
            import torch
            from speechbrain.inference.speaker import EncoderClassifier
        except ImportError as exc:
            raise SystemExit("speechbrain と torchaudio が必要: uv sync --extra speaker") from exc
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        self._torch = torch
        self._model = EncoderClassifier.from_hparams(
            source="speechbrain/spkrec-ecapa-voxceleb",
            run_opts={"device": device},
        )

    def embed(self, samples: Sequence[float]) -> list[float]:
        wav = self._torch.tensor(list(samples), dtype=self._torch.float32).unsqueeze(0)
        with self._torch.no_grad():
            emb = self._model.encode_batch(wav)
        return emb.squeeze().cpu().tolist()


def reference_centroid(embedder: Embedder, ref_dir: Path, window_sec: float = 4.0) -> list[float]:
    vectors: list[list[float]] = []
    win = int(window_sec * SAMPLE_RATE)
    for f in iter_audio(ref_dir):
        pcm = load_pcm(f)
        # 長い参照音声は窓に分けて、それぞれの特徴量を使う
        for start in range(0, max(len(pcm) - win // 2, 1), win):
            chunk = pcm[start : start + win]
            if len(chunk) >= SAMPLE_RATE:
                vectors.append(embedder.embed(chunk))
    if not vectors:
        raise SystemExit(f"参照音声がない: {ref_dir} に対象キャラだけが話す wav を置く")
    log.info("参照音声から %d 個の特徴量を作った", len(vectors))
    return centroid(vectors)


def label_rows(
    rows: list[dict],
    pcm: Sequence[float],
    embedder: Embedder,
    ref: Sequence[float],
    threshold: float,
) -> list[dict]:
    out = []
    for row in rows:
        dur = row["end"] - row["start"]
        labeled = dict(row)
        if dur < MIN_SEGMENT_SEC or dur > MAX_SEGMENT_SEC:
            labeled["speaker_score"] = None
            labeled["is_target"] = False
            labeled["skip_reason"] = "長さが範囲外"
        else:
            a = int(row["start"] * SAMPLE_RATE)
            b = int(row["end"] * SAMPLE_RATE)
            score = cosine(embedder.embed(pcm[a:b]), ref)
            labeled["speaker_score"] = round(score, 4)
            labeled["is_target"] = score >= threshold
        out.append(labeled)
    return out


def filter_all(
    paths: CorpusPaths,
    threshold: float = 0.55,
    device: str = "cpu",
    embedder: Embedder | None = None,
    force: bool = False,
) -> tuple[int, int]:
    """全ての文字起こしに話者ラベルを付ける。戻り値は (対象区間数, 全区間数)。"""
    embedder = embedder or SpeechBrainEmbedder(device)
    ref = reference_centroid(embedder, paths.reference)
    target = total = 0
    for tfile in sorted(paths.transcripts.glob("*.jsonl")):
        out = paths.labeled / tfile.name
        if out.exists() and not force:
            continue
        rows = read_jsonl(tfile)
        if not rows:
            write_jsonl(out, [])
            continue
        pcm = load_pcm(Path(rows[0]["audio"]))
        labeled = label_rows(rows, pcm, embedder, ref, threshold)
        write_jsonl(out, labeled)
        hit = sum(1 for r in labeled if r["is_target"])
        target += hit
        total += len(labeled)
        log.info("%s: %d/%d 区間を対象と判定", tfile.stem, hit, len(labeled))
    return target, total
