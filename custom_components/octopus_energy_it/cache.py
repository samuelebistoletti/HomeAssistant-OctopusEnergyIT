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
    its age. A value is never dropped for its age: a stale value is better
    than none. Only ``forget_all_but`` drops values, by key.

    None is not a value: both lookups return it for a key never stored.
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
        """Make the value of *key* stale; ``last`` still returns it."""
        self.keep_for(key, 0)

    def keep_for(self, key: Hashable, seconds: float) -> None:
        """Treat the stored value of *key* as fresh for *seconds* from now.

        After a failed refresh this sets when the next one is tried, without
        waiting a whole *ttl*. A key never stored stays unknown.
        """
        entry = self._entries.get(key)
        if entry is not None:
            self._entries[key] = (self._clock() + seconds, entry[1])
