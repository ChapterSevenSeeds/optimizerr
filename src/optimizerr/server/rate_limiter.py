from __future__ import annotations

import asyncio


class TransferRateLimiter:
    """A single global token bucket shared by all server <-> worker transfers.

    The limiter reserves time slots in a pipeline. Each `acquire(n)` waits until
    its reserved slot is complete, so the long-run rate of all concurrent
    callers never exceeds the configured bytes-per-second budget.
    """

    def __init__(self, limit_kbps: int) -> None:
        self._lock = asyncio.Lock()
        self._limit_kbps = max(0, int(limit_kbps))
        self._next_free = 0.0

    @property
    def limit_kbps(self) -> int:
        return self._limit_kbps

    async def set_limit_kbps(self, limit_kbps: int) -> None:
        limit_kbps = max(0, int(limit_kbps))
        async with self._lock:
            now = asyncio.get_running_loop().time()
            old_rate = self._limit_kbps * 1024.0
            new_rate = limit_kbps * 1024.0
            backlog = max(0.0, self._next_free - now)
            if old_rate > 0 and new_rate > 0 and backlog > 0:
                backlog = backlog * old_rate / new_rate
            elif new_rate <= 0:
                backlog = 0.0
            self._next_free = now + backlog
            self._limit_kbps = limit_kbps

    async def acquire(self, num_bytes: int) -> None:
        if num_bytes <= 0:
            return
        rate = self._limit_kbps * 1024.0
        if rate <= 0:
            return
        loop = asyncio.get_running_loop()
        async with self._lock:
            # Re-read the rate inside the lock so a live setting change applies
            # to transfers that are about to reserve their next piece.
            rate = self._limit_kbps * 1024.0
            if rate <= 0:
                return
            now = loop.time()
            start = max(now, self._next_free)
            finish = start + num_bytes / rate
            self._next_free = finish
        delay = finish - now
        if delay > 0:
            await asyncio.sleep(delay)
