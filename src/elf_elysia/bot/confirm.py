"""取り消せない操作の前に出す「はい／いいえ」のボタン。

本人にだけ見える返事（ephemeral）に付けるので、ほかの人は押せない。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

import discord

log = logging.getLogger(__name__)

CONFIRM_TIMEOUT = 60  # この秒数だけ待ち、押されなければ何もしない


class ConfirmView(discord.ui.View):
    def __init__(
        self,
        origin: discord.Interaction,
        action: Callable[[], Awaitable[None]],
        *,
        working: str,
        done: str,
        cancelled: str,
        expired: str,
    ):
        super().__init__(timeout=CONFIRM_TIMEOUT)
        self._origin = origin
        self._action = action
        self._working = working
        self._done = done
        self._cancelled = cancelled
        self._expired = expired

    @discord.ui.button(label="はい", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        # Discord には3秒以内に返事が要る。操作は返事を作り終えるまで待つことがあるので、先に表示を変える
        await interaction.response.edit_message(content=self._working, view=None)
        await self._action()
        await interaction.edit_original_response(content=self._done)

    @discord.ui.button(label="いいえ", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content=self._cancelled, view=None)

    async def on_timeout(self) -> None:
        try:
            await self._origin.edit_original_response(content=self._expired, view=None)
        except discord.HTTPException:
            log.debug("確認の表示を片付けられなかった", exc_info=True)
