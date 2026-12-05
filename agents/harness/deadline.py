"""One time budget per turn, shared by every step.

The overall deadline beats every individual limit and retry policy: each step gets
``min(its own limit, time left - reserve)``, a retry only starts if enough time remains,
and once the deadline is reached the harness starts no new work.
"""
from __future__ import annotations

import time
from typing import Callable


class DeadlineExceeded(Exception):
    pass


class Deadline:
    def __init__(self, total_s: float, *, reserve_s: float = 1.5,
                 clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._end = clock() + total_s
        self.total_s = total_s
        self.reserve_s = reserve_s

    def remaining(self) -> float:
        return max(0.0, self._end - self._clock())

    def expired(self) -> bool:
        return self.remaining() <= 0

    def usable(self) -> float:
        """Time left for a step, after keeping the reserve for composing a reply."""
        return max(0.0, self.remaining() - self.reserve_s)

    def can_start(self, minimum_s: float) -> bool:
        return self.usable() >= minimum_s

    def budget(self, own_limit_s: float) -> float:
        return min(own_limit_s, self.usable())
