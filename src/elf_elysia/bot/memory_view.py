"""/elf memory の表示: 長期記憶の一覧と、1つを選んで忘れさせるメニュー。

本人にだけ見える返事（ephemeral）に付ける。選んだあと、「はい」を押すまで消さない。
"""

from __future__ import annotations

import logging

import discord

from elf_elysia.bot.confirm import ConfirmView
from elf_elysia.memory import Memory, MemoryStore

log = logging.getLogger(__name__)

MENU_TIMEOUT = 300  # この秒数で、選ぶメニューを片付ける
MENU_SIZE = 25  # Discord の決まり: 1つのメニューに並べられる数
MAX_MENUS = 4


def list_text(items: list[Memory], max_items: int) -> str:
    rows = [f"{i}. {discord.utils.escape_markdown(str(m))}" for i, m in enumerate(items, 1)]
    return "\n".join(
        [
            f"あなたについて覚えていることよ（{len(items)}件。{max_items}件まで）。",
            *rows,
            "忘れてほしいものがあったら、下から選んでちょうだい。",
        ]
    )


class MemoryView(discord.ui.View):
    def __init__(
        self,
        origin: discord.Interaction,
        memory: MemoryStore,
        user_id: int,
        items: list[Memory],
    ):
        super().__init__(timeout=MENU_TIMEOUT)
        self._origin = origin
        self._memory = memory
        self._user_id = user_id
        self._items = {m.id: m for m in items}
        for start in range(0, min(len(items), MENU_SIZE * MAX_MENUS), MENU_SIZE):
            self.add_item(_Menu(items[start : start + MENU_SIZE], start + 1))

    async def chosen(self, interaction: discord.Interaction, memory_id: int) -> None:
        self.stop()
        text = discord.utils.escape_markdown(str(self._items[memory_id]))

        async def forget() -> None:
            self._memory.delete(self._user_id, memory_id)
            log.info("/elf memory で長期記憶を1件消した (user_id=%s)", self._user_id)

        view = ConfirmView(
            interaction,
            forget,
            working="わかったわ。いま忘れているところよ……",
            done="忘れたわ。続けて見るときは、もう一度 `/elf memory` を使ってね。",
            cancelled="よかった。ちゃんと覚えているわ。",
            expired="返事がなかったから、何も忘れていないわ。",
        )
        await interaction.response.edit_message(
            content=f"これを忘れていいの？\n> {text}", view=view
        )

    async def on_timeout(self) -> None:
        try:
            await self._origin.edit_original_response(view=None)
        except discord.HTTPException:
            log.debug("メニューを片付けられなかった", exc_info=True)


class _Menu(discord.ui.Select):
    def __init__(self, items: list[Memory], first: int):
        super().__init__(
            placeholder=f"忘れてほしいものを選ぶ（{first}〜{first + len(items) - 1}）",
            options=[
                discord.SelectOption(label=f"{i}. {m.text}"[:100], value=str(m.id))
                for i, m in enumerate(items, first)
            ],
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        assert isinstance(self.view, MemoryView)
        await self.view.chosen(interaction, int(self.values[0]))
