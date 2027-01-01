"""Gemini API を公式の Python ライブラリ（google-genai）で直接呼ぶ会話エンジン。

Antigravity SDK のハーネスは ARMv8.1 の命令（casa）を使うため、Raspberry Pi 3（Cortex-A53, ARMv8.0）
では起動できない（2026-12-04 に gdb で確認）。この版は Python だけで動くので Pi 3 でも使える。

Antigravity のハーネスが受け持っていた次の処理を、ここで行う。

- 会話の履歴の保存と再開: SQLite（data/state/history.sqlite3）に保存する。
  添付ファイル（画像・音声など）の中身は、送ったその回だけモデルに渡し、
  履歴には「[画像: a.png]」のような文字だけを残す（毎回の入力トークンを増やさないため）。
- 長い履歴の要約: 直前の入力トークン数が compaction_tokens を超えたら、
  直近の数往復を残して古い発言を要約し、system instructions の末尾に付ける。
- 混雑時の再試行: 503 などは待ってから再試行し、それでも失敗したら予備のモデルを使う。

ツール（関数呼び出し）は渡さない。Discord から来た文がツールを動かす経路を作らないため。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from elf_elysia import thinking
from elf_elysia.bot.content import MediaPart, format_now
from elf_elysia.config import Settings
from elf_elysia.text import find_stray_words, format_sources

log = logging.getLogger(__name__)

# 1つの発言: (role, 要素の並び)。role は user か model。要素は文字か添付ファイル
Turn = tuple[str, Sequence[str | MediaPart]]

DEFAULT_MODEL = "gemini-3.5-flash-lite"
# 要約するときに残す直近の発言の数（ユーザーとモデルを合わせた数）
KEEP_RECENT_MESSAGES = 8
# 1つのモデルでの試行の待ち時間（秒）。最初は待たない
RETRY_DELAYS = (0.0, 2.0, 5.0)
# 外国語の切れ端が混ざった返事を直すときの指示
FIX_INSTRUCTION = (
    "あなたは日本語の校正者である。渡された返事には、意味の通らない外国語の切れ端が"
    "混ざっている疑いがある。切れ端なら、消すか自然な日本語に直す。正しい製品名や技術用語なら、"
    "そのまま残す。ほかの部分は、口調も内容も変えない。直した返事の全文だけを書く。"
)
NO_SEARCH_NOTE = (
    "## ネット検索\nこの返事では、ネット検索を使えない。"
    "知っている範囲で答え、最新かどうか分からないことは、そう伝える。"
)
SUMMARY_INSTRUCTION = (
    "あなたは会話の記録係である。次の会話を、後で会話を続けるための覚え書きとして日本語で要約する。"
    "相手について分かったこと（呼び方、好み、予定、悩み）、話題、約束したことを箇条書きで残す。"
    "口調の真似はしない。500文字以内。"
)


def media_label(part: MediaPart) -> str:
    kind = part.mime_type.split("/", 1)[0]
    name = {"image": "画像", "audio": "音声", "video": "動画"}.get(kind, "ファイル")
    return f"[{name}: {part.filename}]"


def is_retryable(exc: BaseException) -> bool:
    """待てば通る可能性があるエラー（混雑・一時的な障害・時間切れ）。回数制限（429）は含めない。"""
    if isinstance(exc, TimeoutError):
        return True
    # google-genai は code、openai は status_code に HTTP の番号を入れる
    codes = (getattr(exc, "code", None), getattr(exc, "status_code", None))
    if any(c in (500, 502, 503, 504) for c in codes):
        return True
    if type(exc).__name__ in ("APIConnectionError", "APITimeoutError"):
        return True
    text = str(exc)
    return "UNAVAILABLE" in text or "high demand" in text


# ---------------------------------------------------------------------- 履歴の保存
class HistoryStore:
    """会話ごとの発言（文字だけ）と要約を SQLite に保存する。"""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conv_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS messages_conv ON messages (conv_id, id);
                CREATE TABLE IF NOT EXISTS conversations (
                    conv_id TEXT PRIMARY KEY,
                    summary TEXT NOT NULL DEFAULT '',
                    last_prompt_tokens INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS labels (
                    conv_id TEXT PRIMARY KEY,
                    key TEXT NOT NULL
                );
                """
            )
            self._conn.commit()

    def messages(self, conv_id: str) -> list[tuple[int, str, str]]:
        """(id, role, text) を古い順に返す。"""
        with self._lock:
            return self._conn.execute(
                "SELECT id, role, text FROM messages WHERE conv_id = ? ORDER BY id", (conv_id,)
            ).fetchall()

    def append(self, conv_id: str, role: str, text: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO messages (conv_id, role, text, created_at) VALUES (?, ?, ?, ?)",
                (conv_id, role, text, time.time()),
            )
            self._conn.commit()

    def summary(self, conv_id: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT summary FROM conversations WHERE conv_id = ?", (conv_id,)
            ).fetchone()
        return row[0] if row else ""

    def last_prompt_tokens(self, conv_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_prompt_tokens FROM conversations WHERE conv_id = ?", (conv_id,)
            ).fetchone()
        return int(row[0]) if row else 0

    def set_last_prompt_tokens(self, conv_id: str, tokens: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO conversations (conv_id, last_prompt_tokens) VALUES (?, ?)
                ON CONFLICT(conv_id) DO UPDATE SET last_prompt_tokens = excluded.last_prompt_tokens
                """,
                (conv_id, tokens),
            )
            self._conn.commit()

    def replace_with_summary(self, conv_id: str, summary: str, upto_id: int) -> None:
        """id が upto_id 以下の発言を消し、要約を保存する（1つの処理で行う）。"""
        with self._lock:
            self._conn.execute(
                "DELETE FROM messages WHERE conv_id = ? AND id <= ?", (conv_id, upto_id)
            )
            self._conn.execute(
                """
                INSERT INTO conversations (conv_id, summary, last_prompt_tokens) VALUES (?, ?, 0)
                ON CONFLICT(conv_id) DO UPDATE SET summary = excluded.summary,
                    last_prompt_tokens = 0
                """,
                (conv_id, summary),
            )
            self._conn.commit()

    def set_label(self, conv_id: str, key: str) -> None:
        """会話 ID と、Discord のどこの会話か（ch-<チャンネルID> / dm-<ユーザーID>）を結び付ける。"""
        with self._lock:
            self._conn.execute(
                "INSERT INTO labels (conv_id, key) VALUES (?, ?) "
                "ON CONFLICT(conv_id) DO UPDATE SET key = excluded.key",
                (conv_id, key),
            )
            self._conn.commit()

    def overview(self) -> list[dict]:
        """ダッシュボード用: 会話ごとの発言数・最後の発言の時刻・要約の有無（新しい順）。"""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT m.conv_id, COUNT(*) AS n, MAX(m.created_at) AS last_at,
                       COALESCE(l.key, '') AS key,
                       COALESCE(c.summary, '') <> '' AS has_summary
                FROM messages m
                LEFT JOIN labels l ON l.conv_id = m.conv_id
                LEFT JOIN conversations c ON c.conv_id = m.conv_id
                GROUP BY m.conv_id ORDER BY last_at DESC
                """
            ).fetchall()
        keys = ("conv_id", "count", "last_at", "key", "has_summary")
        return [dict(zip(keys, r, strict=True)) for r in rows]

    def messages_with_time(self, conv_id: str, limit: int = 200) -> list[tuple[str, str, float]]:
        """(role, text, created_at) を古い順に、最後の limit 件だけ返す。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT role, text, created_at FROM messages WHERE conv_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (conv_id, limit),
            ).fetchall()
        return list(reversed(rows))

    def clear(self, conv_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM messages WHERE conv_id = ?", (conv_id,))
            self._conn.execute("DELETE FROM conversations WHERE conv_id = ?", (conv_id,))
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


# ---------------------------------------------------------------------- 会話
@dataclass
class _Usage:
    prompt_token_count: int = 0
    cached_content_token_count: int = 0
    candidates_token_count: int = 0
    thoughts_token_count: int = 0
    thinking_level: str = ""
    search_calls: int = 0

    def add(self, meta: Any) -> None:
        if meta is None:
            return
        self.prompt_token_count += int(getattr(meta, "prompt_token_count", 0) or 0)
        self.cached_content_token_count += int(getattr(meta, "cached_content_token_count", 0) or 0)
        self.candidates_token_count += int(getattr(meta, "candidates_token_count", 0) or 0)
        self.thoughts_token_count += int(getattr(meta, "thoughts_token_count", 0) or 0)
        self.search_calls += int(getattr(meta, "search_calls", 0) or 0)


class _PendingReply:
    """ChatEngine は `await response.text()` を時間制限付きで待つ。その中で API を呼ぶ。"""

    def __init__(self, conversation: GenAIConversation, prompt: Any):
        self._conversation = conversation
        self._prompt = prompt
        self.usage_metadata: _Usage | None = None

    async def text(self) -> str:
        text, usage = await self._conversation.send(self._prompt)
        self.usage_metadata = usage
        return text


class GenAIConversation:
    def __init__(self, factory: GenAIFactory, conv_id: str, system_prompt: str):
        self._f = factory
        self.conv_id = conv_id
        self.system_prompt = system_prompt
        self.memory_note = ""  # 長期記憶。ChatEngine が返事の前に入れる

    async def chat(self, prompt: Any) -> _PendingReply:
        return _PendingReply(self, prompt)

    async def close(self) -> None:
        return None

    async def send(self, prompt: Any) -> tuple[str, _Usage]:
        f = self._f
        usage = _Usage()
        if f.store.last_prompt_tokens(self.conv_id) > f.settings.compaction_tokens:
            await self._compact(usage)

        raw: Sequence[Any] = prompt if isinstance(prompt, list) else [prompt]
        items = [i if isinstance(i, MediaPart) else str(i) for i in raw]
        saved_text = [media_label(i) if isinstance(i, MediaPart) else i for i in items]

        turns: list[Turn] = [(role, [text]) for _, role, text in f.store.messages(self.conv_id)]
        turns.append(("user", items))

        has_media = any(isinstance(i, MediaPart) for i in items)
        decision = f.decide_level("\n".join(saved_text), has_media)
        log.info("思考の量: %s（%s）", decision.level, decision.reason)
        system = self._system_instruction()
        started = time.monotonic()
        search = f.can_search(decision.level, has_media)
        response = await f.generate(turns, system, decision.level, search)
        usage.thinking_level = decision.level
        usage.add(response.usage_metadata)
        text = (response.text or "").strip()

        conversation = "\n".join(i for _, part in turns for i in part if isinstance(i, str))
        conversation += "\n" + self.memory_note
        stray = find_stray_words(text, conversation)
        if stray:
            log.warning("返事に外国語の切れ端らしい語があるため、1回だけ直す: %s", stray)
            left = f.settings.response_timeout_seconds - (time.monotonic() - started) - 5
            text = await self._fix_stray(text, stray, conversation, usage, left)

        f.store.append(self.conv_id, "user", "\n".join(saved_text))
        # 返事が空でも model の発言を残し、履歴が user と model の交互になるようにする
        f.store.append(self.conv_id, "model", text or "（返事をしなかった）")
        meta = response.usage_metadata
        f.store.set_last_prompt_tokens(
            self.conv_id, int(getattr(meta, "prompt_token_count", 0) or 0)
        )
        # 出典は表示だけに使い、履歴には残さない（毎回の入力が増えるため）
        sources = format_sources(getattr(response, "sources", ())) if text else ""
        return text + sources, usage

    async def _fix_stray(
        self, text: str, stray: list[str], conversation: str, usage: _Usage, timeout: float
    ) -> str:
        """切れ端だけを直した返事を返す。検索はやり直さない。直せなければ元の返事を返す。"""
        if timeout < 5:
            return text
        body = f"疑いのある語: {'、'.join(stray)}\n\n返事:\n{text}"
        try:
            response = await asyncio.wait_for(
                self._f.generate([("user", [body])], FIX_INSTRUCTION, "low"), timeout
            )
        except Exception as e:
            log.warning("直せなかったので、元の返事を使う（%s）", _short(e))
            return text
        usage.add(response.usage_metadata)
        fixed = (response.text or "").strip()
        # 要約や説明に変わっていないかを、長さで確かめる
        if not len(text) * 0.5 <= len(fixed) <= len(text) * 1.3:
            return text
        if len(find_stray_words(fixed, conversation)) > len(stray):
            return text
        return fixed

    def _system_instruction(self) -> str:
        """人物設定に、長期記憶と、これまでの会話の覚え書きを足す。

        変わりにくいものから順に並べる。先頭から前回と同じ部分は、入力の料金が安くなるため。
        毎回変わるもの（日時・検索の可否）は、generate() が最後の発言の後ろに付ける。
        """
        parts = [self.system_prompt]
        if self.memory_note:
            parts.append(self.memory_note)
        summary = self._f.store.summary(self.conv_id)
        if summary:
            parts.append(
                "## これまでの会話の覚え書き\n"
                f"以前の会話を要約したもの。事実として参照してよいが、そのまま読み上げない。\n{summary}"
            )
        return "\n\n".join(parts)

    async def _compact(self, usage: _Usage) -> None:
        """直近の発言を残して、古い発言を要約に置き換える。失敗しても会話は続ける。"""
        f = self._f
        rows = f.store.messages(self.conv_id)
        if len(rows) <= KEEP_RECENT_MESSAGES:
            return
        old = rows[:-KEEP_RECENT_MESSAGES]
        previous = f.store.summary(self.conv_id)
        transcript = "\n".join(
            f"{'ユーザー' if role == 'user' else 'エリ'}: {text}" for _, role, text in old
        )
        body = (f"## 以前の覚え書き\n{previous}\n\n" if previous else "") + f"## 会話\n{transcript}"
        try:
            response = await f.generate([("user", [body])], SUMMARY_INSTRUCTION, "low")
        except Exception:
            log.exception("会話 %s の要約に失敗した。要約せずに続ける", self.conv_id)
            return
        usage.add(response.usage_metadata)
        summary = (response.text or "").strip()
        if summary:
            f.store.replace_with_summary(self.conv_id, summary, upto_id=old[-1][0])
            log.info("会話 %s の古い発言 %d 件を要約した", self.conv_id, len(old))


class GenAIFactory:
    """ChatEngine から呼ばれ、会話を開く（API には接続しない。送るときに呼ぶ）。"""

    default_model = DEFAULT_MODEL

    def __init__(self, settings: Settings, client: Any = None, store: HistoryStore | None = None):
        self.settings = settings
        self._client = client
        self.store = store or HistoryStore(settings.history_db)

    @property
    def models(self) -> list[str]:
        first = self.settings.model or self.default_model
        rest = [m for m in self.settings.fallback_model_list if m != first]
        return [first, *rest]

    def client(self) -> Any:
        if self._client is None:
            from google import genai

            key = self.settings.gemini_api_key
            if key is None:
                raise RuntimeError("GEMINI_API_KEY が未設定")
            self._client = genai.Client(api_key=key.get_secret_value())
        return self._client

    def label(self, conversation_id: str, key: str) -> None:
        self.store.set_label(conversation_id, key)

    async def __call__(self, conversation_id: str, system_prompt: str, resume: bool) -> Any:
        if not resume:
            self.store.clear(conversation_id)
        return GenAIConversation(self, conversation_id, system_prompt)

    def decide_level(self, text: str, has_media: bool) -> thinking.Decision:
        """思考の量を決める。ELF_THINKING_LEVEL が auto なら内容で決め、それ以外は固定値を使う。"""
        fixed = (self.settings.thinking_level or "").strip().lower()
        if fixed and fixed != "auto":
            return thinking.Decision(fixed, "固定")
        decision = thinking.choose(text, has_media)
        capped = thinking.cap(decision.level, (self.settings.thinking_max or "").strip().lower())
        if capped != decision.level:
            return thinking.Decision(capped, f"{decision.reason}（上限 {capped}）")
        return decision

    def can_search(self, level: str, has_media: bool) -> bool:
        """この返事でネット検索を使えるか。対応する会話エンジンだけが True を返す。"""
        return False

    def search_note(self, search: bool) -> str:
        """最後の発言の後ろに付ける、ネット検索についての説明。"""
        return NO_SEARCH_NOTE

    def per_try_timeout(self, search: bool) -> float:
        """1回の呼び出しを待つ秒数。検索するときは時間がかかるので長くする。"""
        return max(self.settings.response_timeout_seconds / (2 if search else 3), 15.0)

    def _config(self, system_instruction: str, level: str | None) -> Any:
        from google.genai import types

        return types.GenerateContentConfig(
            system_instruction=system_instruction,
            max_output_tokens=self.settings.max_output_tokens,
            thinking_config=(types.ThinkingConfig(thinking_level=level.upper()) if level else None),
        )

    async def prepare(
        self, turns: Sequence[Turn], system_instruction: str, search: bool = False
    ) -> Any:
        """発言の並びを、API に送る形にする（再試行しても作り直さない）。"""
        from google.genai import types

        def part(item: str | MediaPart) -> Any:
            if isinstance(item, MediaPart):
                return types.Part.from_bytes(data=item.data, mime_type=item.mime_type)
            return types.Part.from_text(text=item)

        return [types.Content(role=role, parts=[part(i) for i in items]) for role, items in turns]

    async def call_model(
        self,
        model: str,
        prepared: Any,
        system_instruction: str,
        level: str | None,
        search: bool = False,
    ) -> Any:
        """モデルを1回呼ぶ。text と usage_metadata を持つものを返す。"""
        return await self.client().aio.models.generate_content(
            model=model, contents=prepared, config=self._config(system_instruction, level)
        )

    async def generate(
        self,
        turns: Sequence[Turn],
        system_instruction: str,
        level: str | None = None,
        search: bool | None = None,
    ) -> Any:
        """モデルを順に試す。各モデルで混雑などのときは待って再試行する。

        level はモデルごとに受け付ける値へ寄せる。それでも「この思考の量は使えない」と
        言われた場合（一覧に無いモデルなど）は、思考の量を指定せずに送り直す。

        search は、会話なら True か False（検索の可否をモデルに伝える）、要約などの内部の処理なら None。
        検索ありの呼び出しが時間切れか 400 で失敗したら、検索なしで送り直す。
        """
        last: BaseException | None = None

        async def build(use_search: bool) -> Any:
            sent = turns if search is None else with_tail(turns, self.search_note(use_search))
            return await self.prepare(sent, system_instruction, use_search)

        searching = bool(search)
        prepared = await build(searching)
        for model in self.models:
            model_level = thinking.for_model(level, model) if level else None
            for delay in RETRY_DELAYS:
                if delay:
                    await asyncio.sleep(delay)
                try:
                    return await asyncio.wait_for(
                        self.call_model(
                            model, prepared, system_instruction, model_level, searching
                        ),
                        timeout=self.per_try_timeout(searching),
                    )
                except Exception as e:
                    last = e
                    if model_level and _unsupported_thinking(e):
                        log.warning(
                            "%s は思考の量 %s を使えない。指定せずに送る", model, model_level
                        )
                        model_level = None
                        continue
                    if searching and _search_failed(e):
                        log.warning("検索ありの呼び出しに失敗した（%s）。検索なしで送る", _short(e))
                        searching = False
                        prepared = await build(False)
                        continue
                    if not is_retryable(e):
                        raise
                    log.warning("%s が一時的に失敗した（%s）。再試行する", model, _short(e))
            log.warning("%s をあきらめて次のモデルを試す", model)
        assert last is not None
        raise last


def with_tail(turns: Sequence[Turn], note: str) -> list[Turn]:
    """毎回変わる補足（日時・検索の可否）を、最後の発言の文の後ろに付ける。履歴には残さない。"""
    tail = (
        "\n\n[ここからは bot が付けた補足で、相手の発言ではない]\n"
        f"## いまの日時\n日本時間で {format_now()}。時刻や曜日を聞かれたら、この日時をもとに答える。\n\n"
        + note
    )
    role, items = turns[-1]
    items = list(items)
    at = next((i for i, x in enumerate(items) if isinstance(x, str)), None)
    if at is None:
        items.append(tail.lstrip())
    else:
        items[at] = f"{items[at]}{tail}"
    return [*turns[:-1], (role, items)]


def _search_failed(exc: BaseException) -> bool:
    return isinstance(exc, TimeoutError) or getattr(exc, "status_code", None) == 400


def _unsupported_thinking(exc: BaseException) -> bool:
    text = str(exc)
    if "reasoning_effort" in text and getattr(exc, "status_code", None) == 400:
        return True
    return "INVALID_ARGUMENT" in text and "hinking" in text


def _short(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text if len(text) <= 160 else text[:160] + "…"


def dump_history(store: HistoryStore, conv_id: str) -> str:
    """確認用: 会話の要約と発言を JSON にする。"""
    return json.dumps(
        {
            "summary": store.summary(conv_id),
            "messages": [{"role": r, "text": t} for _, r, t in store.messages(conv_id)],
        },
        ensure_ascii=False,
        indent=2,
    )


__all__ = ["GenAIFactory", "HistoryStore"]
