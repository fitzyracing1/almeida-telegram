"""SQLite store: per-chat memory, ownership, allowlist, kill switch, spend ledger, pending purchases."""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        if path != ":memory:":
            Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.RLock()
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER NOT NULL,
                    role TEXT NOT NULL, content TEXT NOT NULL, ts REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
                CREATE TABLE IF NOT EXISTS allow (user_id INTEGER PRIMARY KEY, added_ts REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, backend TEXT NOT NULL,
                    route TEXT NOT NULL, network TEXT, amount_atomic INTEGER NOT NULL, status TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS seen_updates (update_id INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS pending (chat_id INTEGER PRIMARY KEY, route TEXT NOT NULL, ts REAL NOT NULL);
                """
            )
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # key/value
    def get(self, k: str, default: "str | None" = None) -> "str | None":
        with self._lock:
            row = self._db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    def set(self, k: str, v: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
            self._db.commit()

    # ownership
    def owner(self) -> "int | None":
        v = self.get("owner_id")
        return int(v) if v else None

    def set_owner(self, user_id: int) -> None:
        self.set("owner_id", str(user_id))

    def claim_owner(self, user_id: int) -> bool:
        """Atomically claim ownership if nobody owns this agent yet."""
        with self._lock:
            cur = self._db.execute("INSERT OR IGNORE INTO kv(k,v) VALUES('owner_id',?)", (str(user_id),))
            self._db.commit()
            return cur.rowcount == 1

    # allowlist
    def allow(self, user_id: int) -> None:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO allow(user_id, added_ts) VALUES(?,?)", (user_id, time.time()))
            self._db.commit()

    def deny(self, user_id: int) -> bool:
        with self._lock:
            cur = self._db.execute("DELETE FROM allow WHERE user_id=?", (user_id,))
            self._db.commit()
            return cur.rowcount > 0

    def is_allowed(self, user_id: int) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM allow WHERE user_id=?", (user_id,)).fetchone() is not None

    def allowed(self) -> list[int]:
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT user_id FROM allow ORDER BY user_id")]

    # kill switch
    def killed(self) -> bool:
        return self.get("killed") == "1"

    def set_killed(self, on: bool) -> None:
        self.set("killed", "1" if on else "0")

    # chat memory
    def add_message(self, chat_id: int, role: str, content: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO messages(chat_id, role, content, ts) VALUES(?,?,?,?)",
                             (chat_id, role, content, time.time()))
            self._db.commit()

    def history(self, chat_id: int, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT role, content FROM messages WHERE chat_id=? ORDER BY id DESC LIMIT ?", (chat_id, limit)
            ).fetchall()
        return [{"role": r, "content": c} for r, c in reversed(rows)]

    def forget(self, chat_id: int) -> int:
        with self._lock:
            cur = self._db.execute("DELETE FROM messages WHERE chat_id=?", (chat_id,))
            self._db.commit()
            return cur.rowcount

    def message_count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM messages").fetchone()[0]

    # spend ledger (amounts are atomic USDC units, 6 decimals)
    def ledger_add(self, backend: str, route: str, network: "str | None", amount_atomic: int, status: str) -> int:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO ledger(ts, backend, route, network, amount_atomic, status) VALUES(?,?,?,?,?,?)",
                (time.time(), backend, route, network, amount_atomic, status))
            self._db.commit()
            return int(cur.lastrowid)

    def ledger_set_status(self, row_id: int, status: str) -> None:
        with self._lock:
            self._db.execute("UPDATE ledger SET status=? WHERE id=?", (status, row_id))
            self._db.commit()

    def spent(self, backend: str, since: float = 0.0) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(SUM(amount_atomic),0) FROM ledger WHERE backend=? AND ts>=? AND status!='failed'",
                (backend, since)).fetchone()
        return int(row[0])

    def ledger(self, limit: int = 10) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, backend, route, network, amount_atomic, status FROM ledger ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
        return [dict(zip(("ts", "backend", "route", "network", "amount_atomic", "status"), r)) for r in rows]

    # pending purchases awaiting /confirm
    def set_pending(self, chat_id: int, route: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO pending(chat_id, route, ts) VALUES(?,?,?) "
                             "ON CONFLICT(chat_id) DO UPDATE SET route=excluded.route, ts=excluded.ts",
                             (chat_id, route, time.time()))
            self._db.commit()

    def pop_pending(self, chat_id: int, max_age: float = 600.0) -> "str | None":
        with self._lock:
            row = self._db.execute("SELECT route, ts FROM pending WHERE chat_id=?", (chat_id,)).fetchone()
            self._db.execute("DELETE FROM pending WHERE chat_id=?", (chat_id,))
            self._db.commit()
        if row and time.time() - row[1] <= max_age:
            return row[0]
        return None

    # replay / duplicate protection for Telegram updates
    def mark_update_seen(self, update_id: int, keep: int = 5000) -> bool:
        """Return True if this update_id is new (and remember it); False for a duplicate or a stale replay."""
        with self._lock:
            top = self._db.execute("SELECT COALESCE(MAX(update_id), 0) FROM seen_updates").fetchone()[0]
            if top and update_id <= top - keep:  # far older than anything we keep track of: treat as a replay
                return False
            cur = self._db.execute("INSERT OR IGNORE INTO seen_updates(update_id) VALUES(?)", (update_id,))
            if cur.rowcount == 1:
                self._db.execute("DELETE FROM seen_updates WHERE update_id <= ?", (max(top, update_id) - keep,))
            self._db.commit()
            return cur.rowcount == 1
