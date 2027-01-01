"""会話エンジン（チャンネルごとの会話の管理）。

実際にモデルを呼ぶ部分は3種類あり、settings.backend で選ぶ。
- meta: Meta Model API（Muse Ember など。meta_backend.py）。Raspberry Pi 3 でも動く。
- genai: Gemini API を直接呼ぶ（genai_backend.py）。Raspberry Pi 3 でも動く。既定。
- antigravity: Antigravity SDK（このファイルの AntigravityFactory）。ハーネスが ARMv8.1 以上を要する。

以下は Antigravity を使う場合の説明。

- Discord のチャンネル（DMを含む）ごとに1つの会話を持つ。
- 会話は SDK のセッション保存機能（save_dir + conversation_id）で保存し、
  閉じた会話も次のメッセージで再開する。
- 同時に開いておく会話の数は max_agents に制限する。1会話につき SDK の
  ハーネス（google/antigravity/bin/localharness）が1プロセス動くため、
  ラズパイのメモリ量に合わせて小さくする。
- 組み込みツール（ファイル操作・コマンド実行・Web検索など）は全て無効にし、
  ポリシーでも全ツール呼び出しを拒否する。Discord から来た文がツールを
  動かす経路を残さないためである。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from elf_elysia.config import Settings
from elf_elysia.persona import PersonaStore
from elf_elysia.usage import UsageStore

log = logging.getLogger(__name__)

# 会話に参加するかの判定を待つ秒数
JUDGE_TIMEOUT = 20.0

_NAMESPACE = uuid.UUID("6f1f5c1e-2a8b-4c55-9d0e-0e1f2a3b4c5d")


class AgentHandle(Protocol):
    """会話1つ分。テストでは偽物に差し替える。"""

    async def chat(self, prompt: Any) -> Any: ...

    async def close(self) -> None: ...


AgentFactory = Callable[[str, str, bool], Awaitable[AgentHandle]]
"""(conversation_id, system_prompt, resume) -> AgentHandle"""


@dataclass
class Reply:
    text: str
    prompt_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    estimated_usd: float = 0.0
    searches: int = 0


class BudgetExceeded(Exception):
    """推定費用が上限に達した。period は "day"（1日）または "month"（1か月）。"""

    def __init__(self, period: str = "day"):
        super().__init__(period)
        self.period = period


def is_payment_required(exc: BaseException) -> bool:
    """Gemini API の前払い残高が0のときのエラー（HTTP 402）かどうか。

    SDK がこのエラーをどの例外型で返すかは未確認のため、文字列で判定する。
    """
    text = str(exc)
    return "402" in text and ("Payment" in text or "payment" in text or "PAYMENT" in text)


def is_overloaded(exc: BaseException) -> bool:
    """モデル側の混雑（HTTP 503）か、その再試行が続いて応答待ちの時間切れになったか。"""
    if isinstance(exc, TimeoutError):
        return True
    text = str(exc)
    return "503" in text or "high demand" in text or "UNAVAILABLE" in text


def is_rate_limited(exc: BaseException) -> bool:
    """回数制限（HTTP 429 / RESOURCE_EXHAUSTED）のエラーかどうか。無料枠で起きやすい。

    SDK がこのエラーをどの例外型で返すかは未確認のため、文字列で判定する。
    """
    text = str(exc)
    return "429" in text or "RESOURCE_EXHAUSTED" in text or "rate limit" in text.lower()


def conversation_id_for(key: str, generation: int) -> str:
    """SDK の制約（32文字以上、英数字とハイフンのみ）を満たす ID を作る。"""
    return str(uuid.uuid5(_NAMESPACE, f"{key}#{generation}"))


@dataclass
class _Entry:
    agent: AgentHandle
    prompt_hash: str
    conversation_id: str
    last_used: float


class ChatEngine:
    def __init__(
        self,
        settings: Settings,
        persona: PersonaStore,
        usage: UsageStore,
        factory: AgentFactory | None = None,
    ):
        self.settings = settings
        self.persona = persona
        self.usage = usage
        self._factory = factory or make_factory(settings)
        self._entries: dict[str, _Entry] = {}
        self._key_locks: dict[str, asyncio.Lock] = {}
        self._pool_lock = asyncio.Lock()
        self._reaper: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------ 公開API
    def start(self) -> None:
        if self._reaper is None:
            self._reaper = asyncio.create_task(self._reap_idle_loop())

    async def reply(self, key: str, content: Sequence[Any]) -> Reply:
        if self.usage.over_monthly_budget(self.settings.monthly_budget_usd):
            raise BudgetExceeded("month")
        if self.usage.over_budget(self.settings.daily_budget_usd):
            raise BudgetExceeded("day")
        lock = self._key_locks.setdefault(key, asyncio.Lock())
        async with lock:
            entry = await self._get_or_open(key)
            entry.last_used = time.monotonic()
            prompt: Any = list(content) if len(content) != 1 else content[0]
            try:
                response = await entry.agent.chat(prompt)
                text = await asyncio.wait_for(
                    response.text(), timeout=self.settings.response_timeout_seconds
                )
            except Exception:
                # 失敗した会話はいったん閉じる。次回は保存済みの履歴から再開する
                await self._close_entry(key)
                raise
            entry.last_used = time.monotonic()
            return self._account(text, getattr(response, "usage_metadata", None))

    async def judge(self, instruction: str, body: str) -> str | None:
        """人格も履歴も使わない短い判定。モデルの答えを返す。対応しない会話エンジンなら None。

        上限に達しているときは空文字を返す（モデルを呼ばない）。
        """
        generate = getattr(self._factory, "generate", None)
        if generate is None:
            return None
        if self.usage.over_monthly_budget(
            self.settings.monthly_budget_usd
        ) or self.usage.over_budget(self.settings.daily_budget_usd):
            return ""
        response = await asyncio.wait_for(
            generate([("user", [body])], instruction, "low"), JUDGE_TIMEOUT
        )
        return self._account(response.text or "", response.usage_metadata).text

    async def reset(self, key: str) -> None:
        """会話履歴を捨てて、新しい会話を始める。"""
        lock = self._key_locks.setdefault(key, asyncio.Lock())
        async with lock:
            await self._close_entry(key)
            self.usage.bump_generation(key)

    async def close(self) -> None:
        if self._reaper:
            self._reaper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper
            self._reaper = None
        for key in list(self._entries):
            await self._close_entry(key)

    @property
    def open_conversations(self) -> int:
        return len(self._entries)

    # ------------------------------------------------------------------ 内部処理
    def _account(self, text: str, usage_meta: Any) -> Reply:
        prompt = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
        cached = int(getattr(usage_meta, "cached_content_token_count", 0) or 0)
        output = int(getattr(usage_meta, "candidates_token_count", 0) or 0) + int(
            getattr(usage_meta, "thoughts_token_count", 0) or 0
        )
        searches = int(getattr(usage_meta, "search_calls", 0) or 0)
        cost = self.usage.record(prompt, cached, output, searches=searches)
        return Reply(text.strip(), prompt, cached, output, cost, searches)

    async def _get_or_open(self, key: str) -> _Entry:
        prompt = self.persona.system_prompt
        prompt_hash = self.persona.prompt_hash
        entry = self._entries.get(key)
        if entry is not None and entry.prompt_hash == prompt_hash:
            return entry
        if entry is not None:
            # キャラクター設定が更新された。新しい設定で同じ会話を開き直す
            log.info("設定が更新されたため会話 %s を開き直す", key)
            await self._close_entry(key)

        async with self._pool_lock:
            await self._evict_if_full(exclude=key)
            generation = self.usage.generation(key)
            conv_id = conversation_id_for(key, generation)
            try:
                agent = await self._factory(conv_id, prompt, True)
            except Exception:
                # 保存済みセッションの再開に失敗した場合は、新しい会話として開く
                log.exception("会話 %s の再開に失敗したため新しい会話を開く", key)
                generation = self.usage.bump_generation(key)
                conv_id = conversation_id_for(key, generation)
                agent = await self._factory(conv_id, prompt, False)
            label = getattr(self._factory, "label", None)
            if callable(label):
                label(conv_id, key)  # ダッシュボードで、どのチャンネルの会話かを出すため
            entry = _Entry(agent, prompt_hash, conv_id, time.monotonic())
            self._entries[key] = entry
            return entry

    async def _evict_if_full(self, exclude: str) -> None:
        while len(self._entries) >= max(self.settings.max_agents, 1):
            candidates = [
                (e.last_used, k)
                for k, e in self._entries.items()
                if k != exclude and not self._key_locks.get(k, asyncio.Lock()).locked()
            ]
            if not candidates:
                # 全会話が応答中。上限を一時的に超えて開く
                return
            _, oldest = min(candidates)
            log.info("会話数の上限に達したため %s を閉じる", oldest)
            await self._close_entry(oldest)

    async def _close_entry(self, key: str) -> None:
        entry = self._entries.pop(key, None)
        if entry is None:
            return
        try:
            await entry.agent.close()
        except Exception:
            log.exception("会話 %s を閉じる処理で例外が発生した", key)

    async def _reap_idle_loop(self) -> None:
        interval = max(min(self.settings.agent_idle_seconds / 3, 60), 5)
        while True:
            await asyncio.sleep(interval)
            now = time.monotonic()
            for key, entry in list(self._entries.items()):
                lock = self._key_locks.get(key)
                if lock and lock.locked():
                    continue
                if now - entry.last_used > self.settings.agent_idle_seconds:
                    log.info("使われていない会話 %s を閉じる", key)
                    await self._close_entry(key)


def make_factory(settings: Settings) -> AgentFactory:
    backend = (settings.backend or "genai").strip().lower()
    if backend == "antigravity":
        return AntigravityFactory(settings)
    if backend == "genai":
        from elf_elysia.genai_backend import GenAIFactory

        return GenAIFactory(settings)
    if backend == "meta":
        from elf_elysia.meta_backend import MetaFactory

        return MetaFactory(settings)
    raise ValueError(f"ELF_BACKEND は genai か meta か antigravity: {settings.backend}")


def _to_antigravity(item: Any) -> Any:
    from elf_elysia.bot.content import MediaPart

    if isinstance(item, MediaPart):
        from google.antigravity import from_bytes

        return from_bytes(item.data, item.mime_type, description=item.filename)
    return item


class _AntigravityHandle:
    def __init__(self, agent: Any):
        self._agent = agent

    async def chat(self, prompt: Any) -> Any:
        if isinstance(prompt, list):
            prompt = [_to_antigravity(p) for p in prompt]
        else:
            prompt = _to_antigravity(prompt)
        return await self._agent.chat(prompt)

    async def close(self) -> None:
        await self._agent.__aexit__(None, None, None)


class AntigravityFactory:
    """Antigravity SDK の Agent を、ツール無効・セッション保存ありで起動する。"""

    def __init__(self, settings: Settings):
        self.settings = settings

    async def __call__(self, conversation_id: str, system_prompt: str, resume: bool) -> AgentHandle:
        from google.antigravity import Agent

        agent = Agent(self.build_config(conversation_id, system_prompt, resume))
        await agent.__aenter__()
        return _AntigravityHandle(agent)

    def build_config(self, conversation_id: str, system_prompt: str, resume: bool) -> Any:
        """SDK の LocalAgentConfig を組み立てる（接続はしない。テストから呼べるように分けた）。"""
        from google.antigravity import (
            AgentBehavior,
            CapabilitiesConfig,
            CompactionConfig,
            CustomSystemInstructions,
            GeminiAPIEndpoint,
            GeminiModelOptions,
            LocalAgentConfig,
            ModelTarget,
            ThinkingLevel,
        )
        from google.antigravity.hooks import policy
        from google.antigravity.models import DEFAULT_MODEL
        from google.antigravity.types import SessionContinuationMode

        s = self.settings
        s.ensure_dirs()
        workspace = s.agent_app_dir / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)

        api_key = s.gemini_api_key.get_secret_value() if s.gemini_api_key else None
        endpoint = GeminiAPIEndpoint(
            api_key=api_key,
            options=GeminiModelOptions(
                # auto（内容で決める）は直接呼ぶ版だけの機能。Antigravity 版では low にする
                thinking_level=ThinkingLevel(
                    "low" if s.thinking_level in ("", "auto") else s.thinking_level
                ),
                max_output_tokens=s.max_output_tokens,
            ),
        )
        return LocalAgentConfig(
            model=ModelTarget(name=s.model or DEFAULT_MODEL, endpoint=endpoint),
            # SDK は指定したモデルのほかに画像生成用の既定モデルを自動で加え、そちらには
            # この api_key を使う。渡さないと「APIキーが無い」として起動前に止まる
            api_key=api_key,
            system_instructions=CustomSystemInstructions(text=system_prompt),
            capabilities=CapabilitiesConfig(
                enabled_tools=[],
                enable_subagents=False,
                agent_behavior=AgentBehavior.MINIMAL,
            ),
            policies=[policy.deny_all()],
            tools=[],
            # 長い会話は SDK に要約させ、入力トークンが増え続けないようにする
            compaction_config=CompactionConfig(token_threshold=s.compaction_tokens),
            workspaces=[str(workspace)],
            save_dir=str(s.sessions_dir),
            app_data_dir=str(s.agent_app_dir),
            conversation_id=conversation_id,
            session_continuation_mode=(
                SessionContinuationMode.CREATE_OR_RESUME
                if resume
                else SessionContinuationMode.CREATE_ONLY
            ),
        )
