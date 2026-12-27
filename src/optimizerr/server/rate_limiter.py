from __future__ import annotations

import asyncio


class TransferRateLimiter:
    """A single global token bucket shared by all server <-> worker transfers.

    Transfers take turns in FIFO order. Each `acquire(n)` waits until the bytes
    it is about to send/receive have been paid for at the current rate, so the
    long-run rate of all concurrent callers never exceeds the budget. A live
    rate change wakes waiters immediately and they recompute from the bytes
    still owed, instead of sleeping for their previously calculated delay.
    """

    def __init__(self, limit_kbps: int) -> None:
        self._limit_kbps = max(0, int(limit_kbps))
        self._turn = asyncio.Lock()
        self._changed = asyncio.Event()

    @property
    def limit_kbps(self) -> int:
        return self._limit_kbps

    async def set_limit_kbps(self, limit_kbps: int) -> None:
        self._limit_kbps = max(0, int(limit_kbps))
        changed = self._changed
        self._changed = asyncio.Event()
        changed.set()

    async def acquire(self, num_bytes: int) -> None:
        if num_bytes <= 0:
            return
        loop = asyncio.get_running_loop()
        async with self._turn:
            remaining = float(num_bytes)
            while remaining > 0:
                rate = self._limit_kbps * 1024.0
                if rate <= 0:
                    return
                changed = self._changed
                started = loop.time()
                try:
                    await asyncio.wait_for(changed.wait(), timeout=remaining / rate)
                except asyncio.TimeoutError:
                    if not changed.is_set():
                        return
                # Either the wait elapsed or the rate changed; subtract the bytes
                # paid for during that time and recompute the remainder.
                remaining -= (loop.time() - started) * rate
