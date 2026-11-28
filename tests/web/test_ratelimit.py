import pytest

from sponsorlens.web.ratelimit import CheckLimiter, LimitExceeded


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


def limiter(clock, **kw):
    defaults = {"per_minute": 2, "per_day": 3, "global_per_day": 5, "max_concurrent": 1}
    return CheckLimiter(**{**defaults, **kw}, clock=clock)


def test_per_minute_limit_and_reset(clock):
    lim = limiter(clock)
    lim.acquire("1.2.3.4").release()
    lim.acquire("1.2.3.4").release()
    with pytest.raises(LimitExceeded) as exc:
        lim.acquire("1.2.3.4")
    assert exc.value.scope == "minute" and 0 < exc.value.retry_after <= 60
    clock.t += 61
    lim.acquire("1.2.3.4").release()


def test_per_day_limit(clock):
    lim = limiter(clock, per_minute=10)
    for _ in range(3):
        lim.acquire("a").release()
    with pytest.raises(LimitExceeded) as exc:
        lim.acquire("a")
    assert exc.value.scope == "day"
    lim.acquire("b").release()  # other visitors unaffected


def test_global_daily_cap(clock):
    lim = limiter(clock, per_minute=10, per_day=10, global_per_day=2)
    lim.acquire("a").release()
    lim.acquire("b").release()
    with pytest.raises(LimitExceeded) as exc:
        lim.acquire("c")
    assert exc.value.scope == "global"


def test_concurrency_guard(clock):
    lim = limiter(clock, per_minute=10, per_day=10, global_per_day=10)
    slot = lim.acquire("a")
    with pytest.raises(LimitExceeded) as exc:
        lim.acquire("b")
    assert exc.value.scope == "busy"
    slot.release()
    lim.acquire("b").release()


def test_slot_is_a_context_manager_and_release_is_idempotent(clock):
    lim = limiter(clock, per_minute=10, per_day=10, global_per_day=10)
    with lim.acquire("a"):
        pass
    slot = lim.acquire("a")
    slot.release()
    slot.release()
    lim.acquire("b").release()


def test_rejected_requests_do_not_count(clock):
    lim = limiter(clock, per_minute=1, per_day=10, global_per_day=10)
    lim.acquire("a").release()
    for _ in range(5):
        with pytest.raises(LimitExceeded):
            lim.acquire("a")
    clock.t += 61
    lim.acquire("a").release()


def test_ip_addresses_are_not_stored_in_clear(clock):
    lim = limiter(clock)
    lim.acquire("203.0.113.7").release()
    assert "203.0.113.7" not in repr(lim.__dict__)
