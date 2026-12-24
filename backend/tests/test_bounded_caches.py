"""The explanation cache and its per-key locks are bounded."""

from __future__ import annotations

import threading

from app import main as api
from app.lru import LockTable, LRUCache


def test_the_cache_evicts_the_least_recently_used_entry_one_at_a_time():
    cache = LRUCache(3)
    for key in "abc":
        cache[key] = key.upper()
    assert cache["a"] == "A"  # reading "a" makes "b" the oldest
    cache["d"] = "D"
    assert list(cache) == ["c", "a", "d"] and len(cache) == 3
    assert cache.get("b") is None and cache.get("a") == "A"


def test_the_cache_never_empties_itself_at_the_limit():
    cache = LRUCache(100)
    for i in range(250):
        cache[i] = i
    assert len(cache) == 100 and list(cache)[0] == 150


def test_the_explanation_cache_and_its_locks_are_bounded():
    assert isinstance(api._EXPLANATION_CACHE, LRUCache)
    assert api._EXPLANATION_CACHE.maxsize == api._EXPLANATION_CACHE_MAX
    assert isinstance(api._EXPLANATION_LOCKS, LockTable)
    assert api._EXPLANATION_LOCKS.maxsize == api._EXPLANATION_LOCKS_MAX


def test_one_lock_per_key_and_the_table_stays_bounded():
    table = LockTable(4)
    first = table.lock_for("k")
    assert table.lock_for("k") is first
    for i in range(50):
        table.lock_for(i)
    assert len(table) == 4


def test_a_held_lock_is_never_evicted():
    table = LockTable(2)
    held = table.lock_for("busy")
    held.acquire()
    try:
        for i in range(20):
            table.lock_for(i)
        assert table.lock_for("busy") is held  # a waiter still gets the same lock
    finally:
        held.release()


def test_concurrent_requests_for_one_key_share_its_lock():
    table = LockTable(8)
    seen = []
    threads = [threading.Thread(target=lambda: seen.append(table.lock_for("same"))) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({id(lock) for lock in seen}) == 1
