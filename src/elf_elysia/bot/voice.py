"""ボイスチャンネルでの再生。サーバー（guild）ごとに順番待ちの列を持つ。

送信（再生）は discord.py 2.7 以降の DAVE 対応で動く。ボイスチャンネルの
音声を「聞く」機能は discord.py 本体に無いため、このプロトタイプには含めない
（docs/roadmap.md の段階4を参照）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import tempfile
from pathlib import Path

import discord

log = logging.getLogger(__name__)


class GuildVoice:
    def __init__(self, voice_client: discord.VoiceClient):
        self.voice_client = voice_client
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=8)
        self.auto_speak = True
        self._task = asyncio.create_task(self._worker())

    async def _worker(self) -> None:
        while True:
            audio = await self.queue.get()
            try:
                await self._play(audio)
            except Exception:
                log.exception("音声の再生に失敗した")
            finally:
                self.queue.task_done()

    async def _play(self, audio: bytes) -> None:
        if not self.voice_client.is_connected():
            return
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(audio)
            path = Path(f.name)
        done = asyncio.Event()
        loop = asyncio.get_running_loop()

        def _after(err: Exception | None) -> None:
            if err:
                log.error("再生中にエラー: %s", err)
            loop.call_soon_threadsafe(done.set)

        try:
            source = discord.FFmpegPCMAudio(str(path))
            self.voice_client.play(source, after=_after)
            await done.wait()
        finally:
            path.unlink(missing_ok=True)

    def silence(self) -> None:
        """再生中の音声を止め、順番待ちの音声を捨てる。"""
        while not self.queue.empty():
            self.queue.get_nowait()
            self.queue.task_done()
        self.voice_client.stop()

    async def close(self) -> None:
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        if self.voice_client.is_connected():
            await self.voice_client.disconnect(force=False)


class VoiceManager:
    def __init__(self) -> None:
        self._guilds: dict[int, GuildVoice] = {}

    def get(self, guild_id: int) -> GuildVoice | None:
        gv = self._guilds.get(guild_id)
        if gv and not gv.voice_client.is_connected():
            self._guilds.pop(guild_id, None)
            return None
        return gv

    async def join(self, channel: discord.VoiceChannel | discord.StageChannel) -> GuildVoice:
        current = self.get(channel.guild.id)
        if current:
            await current.voice_client.move_to(channel)
            return current
        vc = await channel.connect(self_deaf=True)
        gv = GuildVoice(vc)
        self._guilds[channel.guild.id] = gv
        return gv

    async def leave(self, guild_id: int) -> bool:
        gv = self._guilds.pop(guild_id, None)
        if gv is None:
            return False
        await gv.close()
        return True

    def enqueue(self, guild_id: int, audio: bytes) -> bool:
        gv = self.get(guild_id)
        if gv is None:
            return False
        try:
            gv.queue.put_nowait(audio)
        except asyncio.QueueFull:
            log.warning("再生待ちが多いため音声を捨てた")
            return False
        return True

    def silence(self) -> None:
        for gv in self._guilds.values():
            gv.silence()

    async def close(self) -> None:
        for gid in list(self._guilds):
            await self.leave(gid)
