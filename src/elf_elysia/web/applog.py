"""bot のログを SQLite にも残す（ダッシュボードで見るため）。oniya-bot の applog.py と同じ考え方。

ログは色々なところ（別のスレッドを含む）から出るので、handler はためておくだけにする。
ダッシュボードの表示の前と、1分ごとの定期処理で、まとめて DB に書き込む。
"""

from __future__ import annotations

import logging
import queue
import sqlite3
import threading
import time
from pathlib import Path

MAX_MESSAGE_CHARS = 4000  # 1件のログの最大文字数（例外の内容を含む）
MAX_QUEUE = 20000  # DB に書き込む前にためておく最大件数（あふれた分は捨てる）


class LogStore:
    def __init__(self, path: Path, keep_days: int = 14):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self.keep_days = keep_days
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS app_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at REAL NOT NULL,
                    level TEXT NOT NULL,
                    logger TEXT NOT NULL,
                    message TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS app_logs_at ON app_logs (at);
                """
            )
            self._conn.commit()

    def add(self, records: list[tuple[float, str, str, str]]) -> None:
        if not records:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT INTO app_logs (at, level, logger, message) VALUES (?, ?, ?, ?)", records
            )
            self._conn.execute(
                "DELETE FROM app_logs WHERE at < ?", (time.time() - self.keep_days * 86400,)
            )
            self._conn.commit()

    def list(
        self,
        *,
        levels: tuple[str, ...] | None = None,
        query: str | None = None,
        before_id: int | None = None,
        limit: int = 200,
    ) -> list[sqlite3.Row]:
        where, args = [], []
        if levels:
            where.append(f"level IN ({','.join('?' * len(levels))})")
            args += list(levels)
        if query:
            where.append("(message LIKE ? OR logger LIKE ?)")
            args += [f"%{query}%", f"%{query}%"]
        if before_id:
            where.append("id < ?")
            args.append(before_id)
        sql = "SELECT * FROM app_logs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def count_since(self, since: float, levels: tuple[str, ...]) -> int:
        with self._lock:
            row = self._conn.execute(
                f"SELECT COUNT(*) FROM app_logs WHERE at >= ? AND level IN ({','.join('?' * len(levels))})",
                (since, *levels),
            ).fetchone()
        return int(row[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class DBLogHandler(logging.Handler):
    def __init__(self, level: int = logging.INFO) -> None:
        super().__init__(level)
        self.pending: queue.Queue[tuple[float, str, str, str]] = queue.Queue(MAX_QUEUE)
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            text = self.format(record)
            if len(text) > MAX_MESSAGE_CHARS:
                text = text[:MAX_MESSAGE_CHARS] + "…"
            self.pending.put_nowait((record.created, record.levelname, record.name, text))
        except queue.Full:
            pass
        except Exception:  # ログの処理で bot を止めない
            self.handleError(record)

    def flush_to(self, store: LogStore) -> int:
        """ためたログを DB に書き込み、書いた件数を返す。"""
        batch = []
        while True:
            try:
                batch.append(self.pending.get_nowait())
            except queue.Empty:
                break
        store.add(batch)
        return len(batch)


handler = DBLogHandler()
