"""Tests for custom_components/octopus_energy_it/cache.py."""

from __future__ import annotations

from custom_components.octopus_energy_it.cache import TimedCache


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _cache(ttl=60):
    clock = _Clock()
    return TimedCache(ttl, clock=clock), clock


def test_unknown_key_has_no_value():
    cache, _clock = _cache()
    assert cache.fresh("a") is None
    assert cache.last("a") is None


def test_value_is_fresh_until_the_ttl_then_only_last():
    cache, clock = _cache(ttl=60)
    assert cache.store("a", [1]) == [1]
    clock.now += 59.9
    assert cache.fresh("a") == [1]
    clock.now += 0.1
    assert cache.fresh("a") is None
    assert cache.last("a") == [1]


def test_falsy_values_are_values():
    cache, clock = _cache()
    cache.store("a", [])
    assert cache.fresh("a") == []
    clock.now += 1000
    assert cache.fresh("a") is None
    assert cache.last("a") == []


def test_store_replaces_the_value_and_restarts_the_ttl():
    cache, clock = _cache(ttl=60)
    cache.store("a", 1)
    clock.now += 50
    cache.store("a", 2)
    clock.now += 50
    assert cache.fresh("a") == 2


def test_keys_are_independent():
    cache, clock = _cache(ttl=60)
    cache.store(("gas", "pdr", 5), "old")
    clock.now += 30
    cache.store(("gas", "pdr", 10), "new")
    clock.now += 40
    assert cache.fresh(("gas", "pdr", 5)) is None
    assert cache.fresh(("gas", "pdr", 10)) == "new"


def test_expire_makes_the_value_stale_but_keeps_it():
    cache, _clock = _cache()
    cache.store("a", 1)
    cache.expire("a")
    assert cache.fresh("a") is None
    assert cache.last("a") == 1


def test_keep_for_sets_when_a_failed_refresh_is_retried():
    cache, clock = _cache(ttl=6 * 3600)
    cache.store("bills", ["b"])
    clock.now += 7 * 3600  # stale: the reader tries to refresh, and fails
    assert cache.fresh("bills") is None
    cache.keep_for("bills", 1800)
    clock.now += 1799
    assert cache.fresh("bills") == ["b"]
    clock.now += 1
    assert cache.fresh("bills") is None
    assert cache.last("bills") == ["b"]


def test_keep_for_a_key_never_stored_sets_when_it_is_asked_again():
    """#74: a failed first request was repeated at every poll."""
    cache, clock = _cache()
    assert cache.due("a")
    cache.keep_for("a", 100)
    assert not cache.due("a")
    assert cache.fresh("a") is None
    assert cache.last("a") is None
    clock.now += 100
    assert cache.due("a")


def test_due_follows_the_freshness_of_a_stored_value():
    cache, clock = _cache(ttl=60)
    cache.store("a", [])
    assert not cache.due("a")
    clock.now += 60
    assert cache.due("a")
    cache.keep_for("a", 10)
    assert not cache.due("a")
    cache.expire("a")
    assert cache.due("a")


def test_expire_ignores_a_key_never_stored():
    cache, _clock = _cache()
    cache.expire("a")
    assert cache.due("a")
    assert cache.last("a") is None


def test_expire_all_makes_every_key_due_and_keeps_the_values():
    cache, _clock = _cache()
    cache.store("a", 1)
    cache.keep_for("b", 100)
    cache.expire_all()
    assert cache.due("a")
    assert cache.due("b")
    assert cache.last("a") == 1


def test_a_key_that_only_waits_is_forgotten_like_a_value():
    cache, _clock = _cache()
    cache.keep_for("a", 100)
    cache.forget_all_but(set())
    assert cache.due("a")


def test_default_clock_is_monotonic_time():
    cache = TimedCache(60)
    cache.store("a", 1)
    assert cache.fresh("a") == 1


def test_a_timed_cache_forgets_the_keys_that_are_not_named():
    cache = TimedCache(60)
    cache.store("a", 1)
    cache.store("b", 2)

    cache.forget_all_but({"a"})

    assert cache.last("a") == 1
    assert cache.last("b") is None
