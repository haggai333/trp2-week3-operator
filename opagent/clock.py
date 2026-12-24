"""Clocks. A simulated week uses SimClock; a live run uses WallClock. Times are seconds; day 1 starts at 0."""
import time

DAY = 86400
HOUR = 3600


class SimClock:
    def __init__(self, t: float = 8 * HOUR):
        self.t = t

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float):
        self.t += seconds


class WallClock:
    def now(self) -> float:
        return time.time()


def day_of(t: float) -> int:
    return int(t // DAY) + 1
