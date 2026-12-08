"""How long a satellite waits before trying again: the link, the audio connection and the microphone alike."""


class Backoff:
    """From the shortest delay, twice as long after each failure in a row, up to the longest; `reset` once it works."""

    def __init__(self, bounds_s: tuple[float, float]) -> None:
        self._shortest, self._longest = bounds_s
        self._next = self._shortest

    def reset(self) -> None:
        self._next = self._shortest

    def next(self) -> float:
        """The delay to wait now; the one after doubles."""
        delay, self._next = self._next, min(self._next * 2, self._longest)
        return delay
