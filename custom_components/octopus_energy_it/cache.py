"""A cache for values that change rarely and must survive a failed refresh."""

from __future__ import annotations

from collections.abc import Callable, Collection, Hashable
import time
from typing import Any


class TimedCache:
    """Values that are fresh for *ttl* seconds and kept after that.

    A reader asks ``fresh`` first and skips its request while the value is
    fresh. When the value is stale it requests a new one and stores it; if
    the request fails it falls back to ``last``, the stored value whatever
    its age, and sets with ``keep_for`` when to try again. A value is never
    dropped for its age: a stale value is better than none. Only
    ``forget_all_but`` drops values, by key.

    None is not a value: both lookups return it for a key never stored. A
    reader whose first request can fail asks ``due`` instead of ``fresh``:
    a key without a value can still be waiting for its next request.
    """

    def __init__(
        self, ttl: float, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """Keep values fresh for *ttl* seconds, measured with *clock*."""
        self._ttl = ttl
        self._clock = clock
        # key -> (time the value stops being fresh, value)
        self._entries: dict[Hashable, tuple[float, Any]] = {}

    def fresh(self, key: Hashable) -> Any | None:
        """Return the value of *key* if it is still fresh, else None."""
        entry = self._entries.get(key)
        if entry is not None and self._clock() < entry[0]:
            return entry[1]
        return None

    def due(self, key: Hashable) -> bool:
        """Return True when it is time to request *key* (again).

        False while its value is fresh, and during the wait that ``keep_for``
        set after a request that gave no value.
        """
        entry = self._entries.get(key)
        return entry is None or self._clock() >= entry[0]

    def last(self, key: Hashable) -> Any | None:
        """Return the value last stored for *key*, fresh or not."""
        entry = self._entries.get(key)
        return entry[1] if entry is not None else None

    def store(self, key: Hashable, value: Any) -> Any:
        """Store *value* as the fresh value of *key* and return it."""
        self._entries[key] = (self._clock() + self._ttl, value)
        return value

    def forget_all_but(self, keys: Collection[Hashable]) -> None:
        """Drop the value of every key that is not in *keys*.

        For a cache whose keys come from an API answer: a key that the API
        no longer names would stay for as long as Home Assistant runs.
        """
        for key in [key for key in self._entries if key not in keys]:
            del self._entries[key]

    def expire(self, key: Hashable) -> None:
        """Make *key* due now; ``last`` still returns its value."""
        if key in self._entries:
            self.keep_for(key, 0)

    def expire_all(self) -> None:
        """Make every key due now, keeping the values for ``last``."""
        for key in self._entries:
            self.keep_for(key, 0)

    def keep_for(self, key: Hashable, seconds: float) -> None:
        """Make *key* due in *seconds*, keeping the value it has.

        After a failed refresh this sets when the next one is tried, without
        waiting a whole *ttl*. A key never stored still has no value, but it
        is not due until then: a request that keeps failing is not repeated
        at every poll.
        """
        entry = self._entries.get(key)
        value = entry[1] if entry is not None else None
        self._entries[key] = (self._clock() + seconds, value)
