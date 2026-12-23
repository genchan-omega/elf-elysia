"""Meta Model API（Muse Ember など）を呼ぶ会話エンジン。

OpenAI 互換の Chat Completions（https://api.meta.ai/v1）を、公式の案内どおり openai ライブラリで呼ぶ。
履歴の保存・要約・再試行・予備のモデルは genai_backend.py と共通で、ここでは送る形だけを変える。

2026-12-23 に muse-ember-1.1 の実際の API で確かめたこと:
- reasoning_effort は minimal / low / medium / high / max を受け付ける。省略すると max になるため、必ず指定する。
- 思考のトークンは completion_tokens に含まれ、出力の上限（max_completion_tokens）も一緒に数えられる。
- 画像は JPEG・PNG・GIF・WebP・ICO。HEIC は 400 エラーになる。
- 音声は mp3 と wav。Discord のボイスメッセージ（ogg）は 400 エラーになるので、ffmpeg で mp3 に変換する。
- 動画（mp4）と PDF は、そのまま送れる。

ツール（関数呼び出し）は渡さない。Discord から来た文がツールを動かす経路を作らないため。
"""

from __future__ import annotations

import asyncio
import base64
import logging
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

from elf_elysia.bot.content import MediaPart
from elf_elysia.genai_backend import GenAIFactory, Turn

log = logging.getLogger(__name__)

BASE_URL = "https://api.meta.ai/v1"
DEFAULT_MODEL = "muse-ember-1.1"
AUDIO_FORMATS = {
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
}
# 思考に使う分として、出力の上限（ELF_MAX_OUTPUT_TOKENS）に足すトークン数
REASONING_HEADROOM = {"minimal": 1024, "low": 2048, "medium": 4096, "high": 8192}
FFMPEG_TIMEOUT = 30.0


async def to_mp3(data: bytes) -> bytes:
    """ffmpeg で音声を mp3（モノラル）に変換する。ファイルは作らない。"""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        *("-loglevel", "error", "-i", "pipe:0", "-vn", "-ac", "1", "-ar", "24000"),
        *("-b:a", "64k", "-f", "mp3", "pipe:1"),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), FFMPEG_TIMEOUT)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("音声の変換が時間内に終わらなかった") from None
    if proc.returncode != 0 or not out:
        raise RuntimeError(f"音声を変換できなかった: {err.decode(errors='replace')[:200]}")
    return out


async def to_openai_part(item: str | MediaPart) -> dict[str, Any]:
    """発言の1要素（文字か添付）を、Chat Completions の content の形にする。"""
    if not isinstance(item, MediaPart):
        return {"type": "text", "text": str(item)}
    mime, data = item.mime_type, item.data
    kind = mime.split("/", 1)[0]
    if kind == "audio":
        fmt = AUDIO_FORMATS.get(mime)
        if fmt is None:
            data, fmt = await to_mp3(data), "mp3"
        encoded = base64.b64encode(data).decode()
        return {"type": "input_audio", "input_audio": {"data": encoded, "format": fmt}}
    if mime == "text/plain":
        text = data.decode("utf-8", errors="replace")
        return {"type": "text", "text": f"[ファイル {item.filename} の中身]\n{text}"}
    url = f"data:{mime};base64,{base64.b64encode(data).decode()}"
    if kind == "image":
        return {"type": "image_url", "image_url": {"url": url}}
    if kind == "video":
        return {"type": "video_url", "video_url": {"url": url}}
    return {"type": "file", "file": {"filename": item.filename, "file_data": url}}


class MetaFactory(GenAIFactory):
    default_model = DEFAULT_MODEL

    @property
    def models(self) -> list[str]:
        """Meta のモデル（muse-…）だけを使う。Gemini の名前が設定に残っていても送らない。"""
        found = [m for m in super().models if m.startswith("muse-")]
        return found or [DEFAULT_MODEL]

    def client(self) -> Any:
        if self._client is None:
            from openai import AsyncOpenAI

            key = self.settings.meta_api_key
            if key is None:
                raise RuntimeError("MODEL_API_KEY が未設定")
            # 再試行と時間制限は generate() で行う
            self._client = AsyncOpenAI(
                api_key=key.get_secret_value(), base_url=BASE_URL, max_retries=0
            )
        return self._client

    async def prepare(self, turns: Sequence[Turn], system_instruction: str) -> Any:
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_instruction}]
        for role, items in turns:
            if len(items) == 1 and isinstance(items[0], str):
                content: Any = items[0]
            else:
                content = [await to_openai_part(i) for i in items]
            messages.append(
                {"role": "assistant" if role == "model" else "user", "content": content}
            )
        return messages

    async def call_model(
        self, model: str, prepared: Any, system_instruction: str, level: str | None
    ) -> Any:
        # system_instruction は prepare() で messages の先頭に入れてある
        limit = self.settings.max_output_tokens + REASONING_HEADROOM.get(level or "high", 8192)
        kwargs = {"reasoning_effort": level} if level else {}
        r = await self.client().chat.completions.create(
            model=model, messages=prepared, max_completion_tokens=limit, **kwargs
        )
        choice = r.choices[0]
        if choice.finish_reason != "stop":
            log.warning("%s の返事が途中で終わった（%s）", model, choice.finish_reason)
        return SimpleNamespace(text=choice.message.content or "", usage_metadata=_usage(r.usage))


def _usage(u: Any) -> SimpleNamespace:
    """使用量を genai_backend と同じ項目名にする。completion_tokens は思考の分を含む。"""
    total = int(getattr(u, "completion_tokens", 0) or 0)
    out = getattr(u, "completion_tokens_details", None)
    inp = getattr(u, "prompt_tokens_details", None)
    thoughts = int(getattr(out, "reasoning_tokens", 0) or 0)
    return SimpleNamespace(
        prompt_token_count=int(getattr(u, "prompt_tokens", 0) or 0),
        cached_content_token_count=int(getattr(inp, "cached_tokens", 0) or 0),
        candidates_token_count=max(total - thoughts, 0),
        thoughts_token_count=thoughts,
    )
