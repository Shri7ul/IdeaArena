"""API key pool with per-key cooldown support (retry-after aware)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class KeyState:
    provider: str
    index: int
    value: str = field(repr=False)
    cooldown_until: float = 0.0

    def __repr__(self) -> str:  # never leak the key in repr/tracebacks
        return f"KeyState(provider={self.provider!r}, index={self.index}, cooling={self.cooldown_until > 0})"


class KeyPool:
    """Holds provider keys, rotates them, and cools down keys that hit 429/401."""

    def __init__(self, keys_by_provider: dict[str, list[str]], clock: Callable[[], float] | None = None):
        self._clock = clock or time.monotonic
        self._keys: dict[str, list[KeyState]] = {}
        self._cursor: dict[str, int] = {}
        for provider, keys in keys_by_provider.items():
            clean = [k.strip() for k in keys if k and k.strip()]
            self._keys[provider] = [KeyState(provider=provider, index=i, value=k) for i, k in enumerate(clean)]
            self._cursor[provider] = 0

    @property
    def clock(self) -> Callable[[], float]:
        return self._clock

    def providers(self) -> list[str]:
        return [p for p, ks in self._keys.items() if ks]

    def has_keys(self, provider: str) -> bool:
        return bool(self._keys.get(provider))

    def all_values(self) -> list[str]:
        return [k.value for ks in self._keys.values() for k in ks]

    def count(self, provider: str) -> int:
        return len(self._keys.get(provider, []))

    def available(self, provider: str, now: float | None = None) -> list[KeyState]:
        now = self._clock() if now is None else now
        keys = self._keys.get(provider, [])
        if not keys:
            return []
        start = self._cursor.get(provider, 0) % len(keys)
        ordered = keys[start:] + keys[:start]
        return [k for k in ordered if k.cooldown_until <= now]

    def next_available(
        self,
        provider: str,
        exclude: set[int] | None = None,
        now: float | None = None,
    ) -> KeyState | None:
        exclude = exclude or set()
        for key in self.available(provider, now=now):
            if key.index not in exclude:
                return key
        return None

    def mark_used(self, key: KeyState) -> None:
        """Advance the round-robin cursor past a key that just succeeded."""
        keys = self._keys.get(key.provider, [])
        if keys:
            self._cursor[key.provider] = (key.index + 1) % len(keys)

    def mark_cooldown(self, key: KeyState, seconds: float, now: float | None = None) -> float:
        """Cool a key down for at least `seconds`; returns the cooldown deadline."""
        now = self._clock() if now is None else now
        deadline = max(key.cooldown_until, now + max(float(seconds), 0.0))
        key.cooldown_until = deadline
        return deadline

    def cooldown_remaining(self, key: KeyState, now: float | None = None) -> float:
        now = self._clock() if now is None else now
        return max(0.0, key.cooldown_until - now)

    def earliest_available_in(self, now: float | None = None) -> float | None:
        """Seconds until any key becomes available, or 0 if one is available now."""
        now = self._clock() if now is None else now
        waits: list[float] = []
        for keys in self._keys.values():
            for key in keys:
                waits.append(max(0.0, key.cooldown_until - now))
        return min(waits) if waits else None

    def snapshot(self, now: float | None = None) -> dict[str, list[dict]]:
        """Safe state summary (no key values) for logs/scores.json."""
        now = self._clock() if now is None else now
        out: dict[str, list[dict]] = {}
        for provider, keys in self._keys.items():
            out[provider] = [
                {
                    "index": k.index,
                    "available": k.cooldown_until <= now,
                    "cooldown_remaining": round(max(0.0, k.cooldown_until - now), 2),
                }
                for k in keys
            ]
        return out
