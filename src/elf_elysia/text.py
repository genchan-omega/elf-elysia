"""Discord への送信と音声合成のための文字列処理。"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from urllib.parse import urlsplit

DISCORD_LIMIT = 2000
SOURCES_PREFIX = "-# 参考: "
_SAFE_URL = re.compile(r"https?://[^\s<>\[\]|`]+")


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
    text = text.split(f"\n{SOURCES_PREFIX}", 1)[0]  # 参考にしたページは読み上げない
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


# ひらがなの直後に出て、日本語に続く小文字の英単語（例: 「それ eas と」）
_STRAY_LATIN = re.compile(r"(?<=[ぁ-ん]) ?([a-z]{2,})(?= ?[ぁ-んァ-ヶ一-龥、。])")
# 日本語の会話にふつう出ない文字（ハングル・キリル・アラビア・デーヴァナーガリー・タイ）
_STRAY_SCRIPT = re.compile(r"[가-힣ᄀ-ᇿЀ-ӿ\u0600-\u06ff\u0900-\u097f\u0e00-\u0e7f]+")
_INLINE_CODE = re.compile(r"`[^`\n]*`")
# 外国語そのものが話題のときは調べない
_ABOUT_LANGUAGE = re.compile(r"[一-龥ァ-ヶー]語|翻訳|訳して|単語|スペル|ハングル")


_KANJI = re.compile(r"[一-龥]")


def _is_japanese_kanji(ch: str) -> bool:
    """日本語の文字コード（cp932）にある漢字か。中国語の簡体字（例: 舰）の多くは入っていない。"""
    try:
        ch.encode("cp932")
    except UnicodeEncodeError:
        return False
    return True


def find_stray_words(reply: str, conversation: str) -> list[str]:
    """返事に紛れ込んだ、意味の通らない外国語の切れ端らしいものを返す。

    モデルがまれに「それ eas と」「犯인을」「舰長」のような文を書くため、送る前に調べる。
    会話に既に出ている語と、コードの中は対象にしない。正しい技術用語を拾うこともある。
    """
    if _ABOUT_LANGUAGE.search(conversation):
        return []
    body = _URL.sub("", _INLINE_CODE.sub("", _CODE_BLOCK.sub("", reply)))
    found = _STRAY_LATIN.findall(body) + _STRAY_SCRIPT.findall(body)
    found += [ch for ch in _KANJI.findall(body) if not _is_japanese_kanji(ch)]
    known = conversation.lower()
    return [word for word in found if word not in known]


def format_sources(urls: Iterable[str], limit: int = 3) -> str:
    """参考にしたページを、Discord の小さい文字の1行にする。表示はドメイン名だけにする。

    ページの題名は他人が書いた文なので使わない。<> で囲み、リンク先の大きなプレビューを出さない。
    """
    links: dict[str, str] = {}
    for url in urls:
        parts = urlsplit(url) if _SAFE_URL.fullmatch(url) else None
        if parts is None or not parts.hostname or len(url) > 400:
            continue
        links.setdefault(parts.hostname.removeprefix("www."), url)
        if len(links) >= limit:
            break
    if not links:
        return ""
    return f"\n\n{SOURCES_PREFIX}" + "・".join(f"[{host}](<{url}>)" for host, url in links.items())


def strip_bot_mention(content: str, bot_id: int, role_id: int | None = None) -> str:
    """bot 本人へのメンションと、bot のロール（招待時に自動で作られる同名のロール）へのメンションを消す。"""
    text = re.sub(rf"<@!?{bot_id}>", "", content)
    if role_id is not None:
        text = re.sub(rf"<@&{role_id}>", "", text)
    return text.strip()
