"""elf-tts-server（GPUサーバー側）を呼び出すクライアント。ラズパイ上で動く。"""

from __future__ import annotations

import logging

import aiohttp

log = logging.getLogger(__name__)


class TTSUnavailable(Exception):
    pass


class TTSClient:
    def __init__(self, base_url: str, token: str | None, timeout_seconds: float):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    async def synthesize(self, text: str, style: str | None = None) -> bytes:
        payload: dict[str, str] = {"text": text}
        if style:
            payload["style"] = style
        try:
            async with (
                aiohttp.ClientSession(timeout=self.timeout) as session,
                session.post(f"{self.base_url}/tts", json=payload, headers=self._headers()) as resp,
            ):
                if resp.status != 200:
                    body = (await resp.text())[:200]
                    raise TTSUnavailable(f"TTSサーバーが {resp.status} を返した: {body}")
                return await resp.read()
        except (TimeoutError, aiohttp.ClientError) as exc:
            raise TTSUnavailable(f"TTSサーバーに接続できない: {exc!r}") from exc

    async def health(self) -> bool:
        try:
            async with (
                aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session,
                session.get(f"{self.base_url}/health", headers=self._headers()) as resp,
            ):
                return resp.status == 200
        except (TimeoutError, aiohttp.ClientError):
            return False
