from __future__ import annotations

import asyncio
import time

# How much time a transfer that fell behind may catch up on.
CATCH_UP_SECONDS = 0.1


class TransferRateLimiter:
    """One speed limit shared by all server <-> worker transfers. 0 means unlimited.

    Every piece is paid for with credit, which grows at the speed of the limit. A piece
    may bring the credit below zero, and then the next piece waits until that is paid
    off. Waits always take a bit too long, and the credit earned in that time makes up
    for it, so transfers really reach the limit.
    """

    def __init__(self, limit_kbps: int) -> None:
        self._bytes_per_second = limit_kbps * 1024
        self._credit = 0.0
        self._updated = time.monotonic()
        self._turn = asyncio.Lock()
        self._changed = asyncio.Event()

    async def set_limit_kbps(self, limit_kbps: int) -> None:
        self._earn()
        self._bytes_per_second = limit_kbps * 1024
        self._changed.set()

    async def acquire(self, num_bytes: int) -> None:
        async with self._turn:
            while self._bytes_per_second > 0:
                self._earn()
                if self._credit >= 0:
                    self._credit -= num_bytes
                    return
                self._changed.clear()
                try:
                    await asyncio.wait_for(
                        self._changed.wait(), timeout=-self._credit / self._bytes_per_second
                    )
                except TimeoutError:
                    pass

    def _earn(self) -> None:
        now = time.monotonic()
        self._credit = min(
            self._credit + (now - self._updated) * self._bytes_per_second,
            self._bytes_per_second * CATCH_UP_SECONDS,
        )
        self._updated = now
