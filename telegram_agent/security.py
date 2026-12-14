"""Call security helpers: constant-time secret compare, per-chat rate limits, token redaction."""
from __future__ import annotations

import hmac
import re
import threading
import time
from collections import defaultdict, deque
from typing import Callable, Iterable

SECRET_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,256}$")  # what Telegram allows for secret_token (1-256), minus weak ones
TOKEN_RE = re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b")  # shape of a Telegram bot token


def secrets_equal(a: "str | None", b: "str | None") -> bool:
    """Constant-time comparison. A missing value never matches."""
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def valid_secret_token(s: str) -> bool:
    return bool(SECRET_TOKEN_RE.match(s or ""))


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    """Strip known secrets and anything shaped like a bot token from text before it is logged or shown."""
    for sec in secrets:
        if sec and len(sec) >= 6:
            text = text.replace(sec, "<redacted>")
    return TOKEN_RE.sub("<bot-token>", text)


class RateLimiter:
    """Sliding-window limiter, per key (chat id). Thread-safe."""

    def __init__(self, max_events: int, window: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.max, self.window, self.clock = max(1, max_events), window, clock
        self._hits: dict = defaultdict(deque)
        self._noticed: dict = {}
        self._lock = threading.Lock()

    def allow(self, key) -> bool:
        now = self.clock()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] >= self.window:
                q.popleft()
            if len(q) >= self.max:
                return False
            q.append(now)
            return True

    def should_notify(self, key) -> bool:
        """True once per window per key, so a flooding chat gets one 'slow down' at most."""
        now = self.clock()
        with self._lock:
            last = self._noticed.get(key)
            if last is None or now - last >= self.window:
                self._noticed[key] = now
                return True
            return False
