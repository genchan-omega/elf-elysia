"""Discord への送信と音声合成のための文字列処理。"""

from __future__ import annotations

import re
import unicodedata

DISCORD_LIMIT = 2000


def split_message(text: str, limit: int = DISCORD_LIMIT) -> list[str]:
    """Discord の文字数上限に収まるよう分割する。

    改行 → 句点 → 空白 の順で区切り位置を探し、見つからなければ上限で切る。
    コードブロック（```）の途中で切れた場合は、閉じて次の塊で開き直す。
    """
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    rest = text
    open_fence: str | None = None
    while rest:
        prefix = f"{open_fence}\n" if open_fence else ""
        budget = limit - len(prefix) - 4  # 閉じる ``` の分を残す
        if len(prefix) + len(rest) <= limit:
            chunks.append(prefix + rest)
            break
        window = rest[:budget]
        cut = -1
        for sep in ("\n\n", "\n", "。", "！", "？", "♪", " "):
            pos = window.rfind(sep)
            if pos >= budget // 2:
                cut = pos + len(sep)
                break
        if cut <= 0:
            cut = budget
        piece, rest = rest[:cut], rest[cut:].lstrip("\n")
        body = prefix + piece
        fence = _unclosed_fence(body)
        if fence:
            body = body.rstrip("\n") + "\n```"
            open_fence = fence
        else:
            open_fence = None
        chunks.append(body)
    return [c for c in chunks if c.strip()]


def _unclosed_fence(text: str) -> str | None:
    fences = re.findall(r"^```[^\n]*", text, flags=re.MULTILINE)
    if len(fences) % 2 == 1:
        return fences[-1]
    return None


_URL = re.compile(r"https?://\S+")
_CUSTOM_EMOJI = re.compile(r"<a?:\w+:\d+>")
_MENTION = re.compile(r"<[@#][!&]?\d+>")
_CODE_BLOCK = re.compile(r"```.*?```", flags=re.DOTALL)
_MD = re.compile(r"[*_`~|>#]+")


def normalize_for_tts(text: str, max_chars: int = 200) -> str:
    """音声合成に渡す文に整える。読めない記号・URL・コードを除き、長さを制限する。"""
    text = _CODE_BLOCK.sub("", text)
    text = _URL.sub("", text)
    text = _CUSTOM_EMOJI.sub("", text)
    text = _MENTION.sub("", text)
    text = _MD.sub("", text)
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in "♪♡☆★":
            continue
        if cat == "So":  # 絵文字など
            continue
        out.append(ch)
    text = re.sub(r"\s+", " ", "".join(out)).strip()
    if len(text) > max_chars:
        cut = max(text.rfind(p, 0, max_chars) for p in "。！？!?")
        text = text[: cut + 1] if cut > max_chars // 3 else text[:max_chars]
    return text


def strip_bot_mention(content: str, bot_id: int, role_id: int | None = None) -> str:
    """bot 本人へのメンションと、bot のロール（招待時に自動で作られる同名のロール）へのメンションを消す。"""
    text = re.sub(rf"<@!?{bot_id}>", "", content)
    if role_id is not None:
        text = re.sub(rf"<@&{role_id}>", "", text)
    return text.strip()
