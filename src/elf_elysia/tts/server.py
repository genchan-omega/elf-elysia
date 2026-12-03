"""音声合成の中継サーバー（GPUサーバー側で動かす）。

ラズパイの bot からは常に `POST /tts {"text": ..., "style": ...}` → audio/wav で呼ぶ。
実際の合成は、同じマシンで動かす合成エンジンのAPIに転送する。合成エンジンを
入れ替えても bot 側を変えなくてよいように、この層で差を吸収する。

バックエンド（ELF_TTS_BACKEND）:
- dummy            : 文字数に比例した長さのビープ音を返す（配線の確認用）
- gpt_sovits       : GPT-SoVITS の api_v2.py（POST /tts）へ転送する
- style_bert_vits2 : Style-Bert-VITS2 の server_fastapi.py（GET /voice）へ転送する

環境変数:
    ELF_TTS_BACKEND=dummy|gpt_sovits|style_bert_vits2
    ELF_TTS_HOST=0.0.0.0  ELF_TTS_PORT=8765
    ELF_TTS_TOKEN=...                 （bot と共有する秘密の文字列。空なら認証なし）
    ELF_TTS_UPSTREAM_URL=http://127.0.0.1:9880
    ELF_TTS_REF_AUDIO=/path/ref.wav   （gpt_sovits: 参照音声。サーバー上のパス）
    ELF_TTS_REF_TEXT=...              （gpt_sovits: 参照音声の書き起こし）
    ELF_TTS_SBV2_MODEL=elysia         （style_bert_vits2: モデル名）
"""

from __future__ import annotations

import argparse
import hmac
import io
import logging
import math
import os
import struct
import wave
from dataclasses import dataclass
from typing import Protocol

import aiohttp
from aiohttp import web

log = logging.getLogger(__name__)

MAX_TEXT = 500


class Backend(Protocol):
    async def synthesize(self, text: str, style: str | None) -> bytes: ...


def beep_wav(seconds: float, freq: float = 660.0, rate: int = 22050) -> bytes:
    n = max(int(seconds * rate), 1)
    frames = bytearray()
    for i in range(n):
        env = min(1.0, i / (rate * 0.01), (n - i) / (rate * 0.01))
        val = int(0.2 * env * 32767 * math.sin(2 * math.pi * freq * i / rate))
        frames += struct.pack("<h", val)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return buf.getvalue()


class DummyBackend:
    async def synthesize(self, text: str, style: str | None) -> bytes:
        return beep_wav(min(0.08 * len(text), 6.0))


@dataclass
class GptSovitsBackend:
    upstream: str
    ref_audio: str
    ref_text: str

    async def synthesize(self, text: str, style: str | None) -> bytes:
        payload = {
            "text": text,
            "text_lang": "ja",
            "ref_audio_path": self.ref_audio,
            "prompt_text": self.ref_text,
            "prompt_lang": "ja",
            "text_split_method": "cut5",
            "media_type": "wav",
            "streaming_mode": False,
        }
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as s,
            s.post(f"{self.upstream}/tts", json=payload) as r,
        ):
            if r.status != 200:
                raise RuntimeError(f"GPT-SoVITS: {r.status} {(await r.text())[:200]}")
            return await r.read()


@dataclass
class StyleBertVits2Backend:
    upstream: str
    model_name: str

    async def synthesize(self, text: str, style: str | None) -> bytes:
        params = {"text": text, "model_name": self.model_name, "language": "JP"}
        if style:
            params["style"] = style
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as s,
            s.get(f"{self.upstream}/voice", params=params) as r,
        ):
            if r.status != 200:
                raise RuntimeError(f"Style-Bert-VITS2: {r.status} {(await r.text())[:200]}")
            return await r.read()


def backend_from_env(env: dict[str, str] | None = None) -> Backend:
    env = dict(os.environ if env is None else env)
    name = env.get("ELF_TTS_BACKEND", "dummy")
    upstream = env.get("ELF_TTS_UPSTREAM_URL", "http://127.0.0.1:9880").rstrip("/")
    if name == "dummy":
        return DummyBackend()
    if name == "gpt_sovits":
        return GptSovitsBackend(upstream, env["ELF_TTS_REF_AUDIO"], env.get("ELF_TTS_REF_TEXT", ""))
    if name == "style_bert_vits2":
        return StyleBertVits2Backend(upstream, env.get("ELF_TTS_SBV2_MODEL", "elysia"))
    raise ValueError(f"未知のバックエンド: {name}")


def create_app(backend: Backend, token: str | None) -> web.Application:
    @web.middleware
    async def auth(request: web.Request, handler):  # type: ignore[no-untyped-def]
        if token:
            given = request.headers.get("Authorization", "")
            if not hmac.compare_digest(given, f"Bearer {token}"):
                return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    async def health(_: web.Request) -> web.Response:
        return web.json_response({"ok": True, "backend": type(backend).__name__})

    async def tts(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "JSONが必要"}, status=400)
        text = str(body.get("text", "")).strip()
        if not text:
            return web.json_response({"error": "text が空"}, status=400)
        if len(text) > MAX_TEXT:
            return web.json_response({"error": f"text は{MAX_TEXT}文字まで"}, status=413)
        try:
            audio = await backend.synthesize(text, body.get("style"))
        except Exception as exc:
            log.exception("合成に失敗した")
            return web.json_response({"error": str(exc)[:300]}, status=502)
        return web.Response(body=audio, content_type="audio/wav")

    app = web.Application(middlewares=[auth], client_max_size=64 * 1024)
    app.router.add_get("/health", health)
    app.router.add_post("/tts", tts)
    return app


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="elf-tts-server")
    parser.add_argument("--host", default=os.environ.get("ELF_TTS_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("ELF_TTS_PORT", "8765")))
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("ELF_TTS_TOKEN") or None
    if not token and args.host not in ("127.0.0.1", "localhost"):
        log.warning("ELF_TTS_TOKEN が未設定のまま %s で待ち受ける", args.host)
    web.run_app(create_app(backend_from_env(), token), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
