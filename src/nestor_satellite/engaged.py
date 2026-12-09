"""What occupies the device, for its body to show it: a robot raises its head while anything does, and lowers it once
nothing does. The SDK keeps the set itself, from the microphone's waking, the media sessions and the tool calls; the
body hears the whole set each time it changes (`Body.engaged`)."""

from collections import Counter
from collections.abc import Callable, Generator
from contextlib import contextmanager
from enum import StrEnum


class Use(StrEnum):
    """One thing that occupies the device. The same names in the TypeScript and Rust SDKs."""

    VOICE = "voice"  # awake to the conversation: its microphone goes to the core
    CALL = "call"  # a call a person opened through it
    LIVE = "live"  # a person watches through its camera
    SNAPSHOT = "snapshot"  # a still picture being taken
    TOOL = "tool"  # one of its tools runs for the assistant


type Engaged = Callable[[frozenset[Use]], None]  # returns at once


class Engagement:
    """The uses in progress, each counted: `changed` hears the whole set once whenever a change of uses changes it."""

    def __init__(self, changed: Engaged) -> None:
        self._changed = changed
        self._counts: Counter[Use] = Counter()

    @property
    def uses(self) -> frozenset[Use]:
        return frozenset(+self._counts)

    def begin(self, *uses: Use) -> None:
        """Uses beginning together: the body hears the new set once."""
        before = self.uses
        self._counts.update(uses)
        self._tell(before)

    def end(self, *uses: Use) -> None:
        before = self.uses
        self._counts.subtract(uses)
        self._tell(before)

    @contextmanager
    def using(self, use: Use) -> Generator[None]:
        self.begin(use)
        try:
            yield
        finally:
            self.end(use)

    def _tell(self, before: frozenset[Use]) -> None:
        if self.uses != before:
            self._changed(self.uses)
