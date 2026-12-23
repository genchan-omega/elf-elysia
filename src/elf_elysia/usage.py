"""トークン使用量の記録と、1日・1か月あたりの推定費用の上限判定。

日付の区切りは日本時間。費用は設定した単価からの推定値であり、
Google の請求額と一致する保証はない（正確な額は Google Cloud の請求画面で確認する）。
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class Prices:
    input_per_mtok: float
    output_per_mtok: float
    cached_input_ratio: float = 0.05
    search_per_1k: float = 0.0  # ネット検索1,000回あたり（USD）

    def estimate(self, prompt: int, cached: int, output: int, searches: int = 0) -> float:
        uncached = max(prompt - cached, 0)
        cost_in = (uncached + cached * self.cached_input_ratio) * self.input_per_mtok
        tokens = (cost_in + output * self.output_per_mtok) / 1_000_000
        return tokens + searches * self.search_per_1k / 1000


@dataclass(frozen=True)
class DailyUsage:
    day: str
    calls: int
    prompt_tokens: int
    cached_tokens: int
    output_tokens: int
    estimated_usd: float
    searches: int = 0


def today_jst(now: datetime | None = None) -> str:
    return (now or datetime.now(JST)).astimezone(JST).strftime("%Y-%m-%d")


def this_month_jst(now: datetime | None = None) -> str:
    return (now or datetime.now(JST)).astimezone(JST).strftime("%Y-%m")


class UsageStore:
    def __init__(self, db_path: Path, prices: Prices):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._lock = threading.Lock()
        self.prices = prices
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS usage (
                    day TEXT PRIMARY KEY,
                    calls INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    cached_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    estimated_usd REAL NOT NULL DEFAULT 0
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_generation (
                    key TEXT PRIMARY KEY,
                    generation INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            # 検索の回数は後から足した列。前の版で作ったデータベースには無いので加える
            columns = {row[1] for row in self._conn.execute("PRAGMA table_info(usage)")}
            if "searches" not in columns:
                self._conn.execute(
                    "ALTER TABLE usage ADD COLUMN searches INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.commit()

    def record(
        self, prompt: int, cached: int, output: int, day: str | None = None, searches: int = 0
    ) -> float:
        cost = self.prices.estimate(prompt, cached, output, searches)
        day = day or today_jst()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO usage (day, calls, prompt_tokens, cached_tokens, output_tokens,
                                   estimated_usd, searches)
                VALUES (?, 1, ?, ?, ?, ?, ?)
                ON CONFLICT(day) DO UPDATE SET
                    calls = calls + 1,
                    prompt_tokens = prompt_tokens + excluded.prompt_tokens,
                    cached_tokens = cached_tokens + excluded.cached_tokens,
                    output_tokens = output_tokens + excluded.output_tokens,
                    estimated_usd = estimated_usd + excluded.estimated_usd,
                    searches = searches + excluded.searches
                """,
                (day, prompt, cached, output, cost, searches),
            )
            self._conn.commit()
        return cost

    def get(self, day: str | None = None) -> DailyUsage:
        day = day or today_jst()
        with self._lock:
            row = self._conn.execute(
                "SELECT calls, prompt_tokens, cached_tokens, output_tokens, estimated_usd, searches "
                "FROM usage WHERE day = ?",
                (day,),
            ).fetchone()
        if row is None:
            return DailyUsage(day, 0, 0, 0, 0, 0.0)
        return DailyUsage(day, *row)

    def over_budget(self, budget_usd: float, day: str | None = None) -> bool:
        if budget_usd <= 0:
            return False
        return self.get(day).estimated_usd >= budget_usd

    def recent_days(self, days: int = 30) -> list[DailyUsage]:
        """記録のある日を新しい順に返す（最大 days 件）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT day, calls, prompt_tokens, cached_tokens, output_tokens, estimated_usd, "
                "searches FROM usage ORDER BY day DESC LIMIT ?",
                (days,),
            ).fetchall()
        return [DailyUsage(*r) for r in rows]

    def month_usd(self, month: str | None = None) -> float:
        """指定した月（YYYY-MM、既定は今月）の推定費用の合計。"""
        month = month or this_month_jst()
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(estimated_usd), 0) FROM usage WHERE substr(day, 1, 7) = ?",
                (month,),
            ).fetchone()
        return float(row[0])

    def month_remaining(self, budget_usd: float) -> float | None:
        """今月の上限から、今月の推定費用を引いた残り。上限が無ければ None。"""
        if budget_usd <= 0:
            return None
        return max(budget_usd - self.month_usd(), 0.0)

    def over_monthly_budget(self, budget_usd: float, month: str | None = None) -> bool:
        if budget_usd <= 0:
            return False
        return self.month_usd(month) >= budget_usd

    # 会話のリセット回数。conversation_id の生成に使う
    def generation(self, key: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT generation FROM conversation_generation WHERE key = ?", (key,)
            ).fetchone()
        return int(row[0]) if row else 0

    def bump_generation(self, key: str) -> int:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO conversation_generation (key, generation) VALUES (?, 1)
                ON CONFLICT(key) DO UPDATE SET generation = generation + 1
                """,
                (key,),
            )
            self._conn.commit()
        return self.generation(key)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
