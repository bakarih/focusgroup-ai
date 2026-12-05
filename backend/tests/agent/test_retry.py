import pytest

from app.agent.retry import retry_async


class Transient(Exception):
    pass


class Fatal(Exception):
    pass


def make_flaky(failures: list[Exception], value="ok"):
    calls = {"n": 0}

    async def fn():
        calls["n"] += 1
        if failures:
            raise failures.pop(0)
        return value

    return fn, calls


async def test_returns_first_success_without_sleeping():
    sleeps = []

    async def sleep(d):
        sleeps.append(d)

    fn, calls = make_flaky([])
    assert await retry_async(fn, is_retryable=lambda e: True, sleep=sleep) == "ok"
    assert calls["n"] == 1
    assert sleeps == []


async def test_retries_retryable_errors_with_exponential_backoff():
    sleeps = []

    async def sleep(d):
        sleeps.append(d)

    fn, calls = make_flaky([Transient(), Transient()])
    result = await retry_async(
        fn,
        attempts=4,
        base_delay=1.0,
        max_delay=100.0,
        is_retryable=lambda e: isinstance(e, Transient),
        sleep=sleep,
        rand=lambda: 1.0,  # jitter factor = 1.0, so delays are exact
    )
    assert result == "ok"
    assert calls["n"] == 3
    assert sleeps == [1.0, 2.0]


async def test_jitter_keeps_delay_between_half_and_full():
    sleeps = []

    async def sleep(d):
        sleeps.append(d)

    fn, _ = make_flaky([Transient()])
    await retry_async(
        fn, base_delay=4.0, is_retryable=lambda e: True, sleep=sleep, rand=lambda: 0.0
    )
    assert sleeps == [2.0]


async def test_delay_is_capped():
    sleeps = []

    async def sleep(d):
        sleeps.append(d)

    fn, _ = make_flaky([Transient()] * 3)
    await retry_async(
        fn, attempts=5, base_delay=10.0, max_delay=15.0, is_retryable=lambda e: True, sleep=sleep, rand=lambda: 1.0
    )
    assert sleeps == [10.0, 15.0, 15.0]


async def test_non_retryable_error_raises_immediately():
    async def sleep(d):
        raise AssertionError("must not sleep")

    fn, calls = make_flaky([Fatal()])
    with pytest.raises(Fatal):
        await retry_async(fn, is_retryable=lambda e: isinstance(e, Transient), sleep=sleep)
    assert calls["n"] == 1


async def test_gives_up_after_max_attempts_and_raises_last_error():
    async def sleep(d):
        return None

    fn, calls = make_flaky([Transient("1"), Transient("2"), Transient("3")])
    with pytest.raises(Transient, match="3"):
        await retry_async(fn, attempts=3, is_retryable=lambda e: True, sleep=sleep)
    assert calls["n"] == 3


async def test_on_retry_callback_sees_each_attempt():
    seen = []

    async def sleep(d):
        return None

    fn, _ = make_flaky([Transient()])
    await retry_async(
        fn,
        is_retryable=lambda e: True,
        sleep=sleep,
        rand=lambda: 1.0,
        on_retry=lambda attempt, exc, delay: seen.append((attempt, type(exc).__name__, delay)),
    )
    assert seen == [(1, "Transient", 0.5)]
