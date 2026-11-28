"""In-process rate limiting for the public /check endpoint.

Per visitor (salted hash of the IP, never the IP itself): N per minute and M per day. A global
daily cap bounds API spend, and a concurrency cap bounds memory/CPU. State is in memory only,
so it resets on restart and is per process (fine for a single small instance).
"""

import hashlib
import math
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

MINUTE = 60.0
DAY = 86_400.0


def _wait(window: float, elapsed: float) -> int:
    return max(1, math.ceil(window - elapsed))


class LimitExceeded(Exception):
    def __init__(self, scope: str, retry_after: int) -> None:
        super().__init__(scope)
        self.scope = scope  # "minute" | "day" | "global" | "busy"
        self.retry_after = retry_after


@dataclass
class Slot:
    _limiter: "CheckLimiter"
    _released: bool = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._limiter._release()

    def __enter__(self) -> "Slot":
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


class CheckLimiter:
    def __init__(
        self,
        per_minute: int,
        per_day: int,
        global_per_day: int,
        max_concurrent: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.per_minute = per_minute
        self.per_day = per_day
        self.global_per_day = global_per_day
        self.max_concurrent = max_concurrent
        self._clock = clock
        self._salt = secrets.token_bytes(16)
        self._visitors: dict[str, deque[float]] = {}
        self._global: deque[float] = deque()
        self._running = 0
        self._lock = threading.Lock()

    def _key(self, client: str) -> str:
        return hashlib.sha256(self._salt + client.encode()).hexdigest()[:24]

    @staticmethod
    def _trim(q: deque[float], now: float, window: float) -> None:
        while q and now - q[0] >= window:
            q.popleft()

    def acquire(self, client: str) -> Slot:
        now = self._clock()
        key = self._key(client)
        with self._lock:
            hits = self._visitors.setdefault(key, deque())
            self._trim(hits, now, DAY)
            self._trim(self._global, now, DAY)
            last_minute = [t for t in hits if now - t < MINUTE]
            if len(last_minute) >= self.per_minute:
                raise LimitExceeded("minute", _wait(MINUTE, now - last_minute[0]))
            if len(hits) >= self.per_day:
                raise LimitExceeded("day", _wait(DAY, now - hits[0]))
            if len(self._global) >= self.global_per_day:
                raise LimitExceeded("global", _wait(DAY, now - self._global[0]))
            if self._running >= self.max_concurrent:
                raise LimitExceeded("busy", 10)
            hits.append(now)
            self._global.append(now)
            self._running += 1
            # Drop idle visitors so memory stays bounded.
            if len(self._visitors) > 10_000:
                for k in [k for k, q in self._visitors.items() if not q]:
                    del self._visitors[k]
        return Slot(self)

    def _release(self) -> None:
        with self._lock:
            self._running = max(0, self._running - 1)
