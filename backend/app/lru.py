"""Bounded, thread-safe containers for in-process caches.

``LRUCache`` is a dict that keeps at most ``maxsize`` entries: a read or write
moves an entry to the young end, and a write past the limit evicts the oldest
one. ``LockTable`` hands out one lock per key, keeps at most ``maxsize``, and
never evicts a lock that is held, so two requests that wait on the same key
still share one lock.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any, Hashable


class LRUCache(OrderedDict):
    """A dict bounded to ``maxsize`` entries, least recently used evicted first."""

    def __init__(self, maxsize: int):
        if maxsize < 1:
            raise ValueError("maxsize must be at least 1")
        super().__init__()
        self.maxsize = maxsize
        self._lock = threading.RLock()

    def __getitem__(self, key: Hashable) -> Any:
        with self._lock:
            value = super().__getitem__(key)
            self.move_to_end(key)
            return value

    def get(self, key: Hashable, default: Any = None) -> Any:
        with self._lock:
            return self[key] if key in self else default

    def __setitem__(self, key: Hashable, value: Any) -> None:
        with self._lock:
            super().__setitem__(key, value)
            self.move_to_end(key)
            while len(self) > self.maxsize:
                self.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            super().clear()


class LockTable:
    """One ``threading.Lock`` per key, at most ``maxsize`` kept. A lock that is
    held is never evicted; the table can briefly exceed ``maxsize`` only while
    more than ``maxsize`` keys are held at once."""

    def __init__(self, maxsize: int):
        self.maxsize = maxsize
        self._locks: OrderedDict[Hashable, threading.Lock] = OrderedDict()
        self._guard = threading.Lock()

    def lock_for(self, key: Hashable) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(key)
            if lock is None:
                lock = self._locks[key] = threading.Lock()
            self._locks.move_to_end(key)
            if len(self._locks) > self.maxsize:
                for old in [k for k, held in self._locks.items() if k != key and not held.locked()]:
                    del self._locks[old]
                    if len(self._locks) <= self.maxsize:
                        break
            return lock

    def __len__(self) -> int:
        with self._guard:
            return len(self._locks)

    def clear(self) -> None:
        with self._guard:
            self._locks.clear()
