"""Retries with exponential backoff and jitter (ADR-0002).

One policy, in one place, with injectable sleep and randomness so tests can
check the exact delays. The Anthropic client's own retries are turned off
(max_retries=0) so the two policies never stack.
"""

import asyncio
import random
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    attempts: int = 4,
    base_delay: float = 0.5,
    max_delay: float = 8.0,
    is_retryable: Callable[[BaseException], bool] = lambda exc: False,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    rand: Callable[[], float] = random.random,
    on_retry: Callable[[int, BaseException, float], None] | None = None,
) -> T:
    """Call fn until it succeeds, a non-retryable error happens, or attempts run out.

    Delay before retry n (1-based) is min(max_delay, base_delay * 2**(n-1)),
    scaled by a jitter factor in [0.5, 1.0] so many clients don't retry in
    lockstep. Only `Exception`s are caught: a BaseException (process shutdown,
    cancellation) always propagates.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except Exception as exc:
            if attempt == attempts or not is_retryable(exc):
                raise
            delay = min(max_delay, base_delay * 2 ** (attempt - 1)) * (0.5 + rand() / 2)
            if on_retry is not None:
                on_retry(attempt, exc, delay)
            await sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover -- the last attempt above returns or raises
