"""The device's volume: a software gain, from 0 (silence) to 100 (the sound unchanged), on everything it plays (the
core's voice, a call, the chime, the recorded voice), applied in its one way into the speaker (`Playback`).

Every device that plays audio offers it to the assistant as the built-in tool `volume`, declared by the SDK (an
application cannot declare a tool of that name); the application reads and changes the same level, e.g. from hardware
buttons (`Satellite.volume`). The level is kept in the device's state, next to its token, so a restart keeps it.
"""

import logging
import sys
from array import array
from collections.abc import Callable
from typing import Any

from nestor_satellite.i18n import Messages
from nestor_satellite.pairing import FULL_VOLUME
from nestor_satellite.protocol import Risk, ToolSpec
from nestor_satellite.tools import VOLUME, Tool

logger = logging.getLogger(__name__)

STEP = 15  # what `up` and `down` move by
PARAMETERS = {
    "type": "object",
    "properties": {
        "change": {"type": "string", "enum": ["up", "down", "set"]},
        "level": {"type": "integer", "minimum": 0, "maximum": 100},
    },
    "required": ["change"],
    "additionalProperties": False,
}
DESCRIPTION = "Turn this device's sound up or down, or set it to a level from 0 to 100."


class Volume:
    """The level of one device: read at start, kept by `keep` at each change."""

    def __init__(self, level: int, keep: Callable[[int], None], messages: Messages) -> None:
        self._level, self._keep, self._messages = level, keep, messages

    @property
    def level(self) -> int:
        return self._level

    def set(self, level: int) -> int:
        """Set the level, clamped to 0..100, and keep it for the next start; the level now."""
        self._level = max(0, min(FULL_VOLUME, int(level)))
        try:
            self._keep(self._level)
        except OSError as error:
            logger.warning("%s", self._messages("volume-not-kept", error=str(error) or type(error).__name__))
        return self._level

    def apply(self, pcm: bytes) -> bytes:
        """`pcm` (16-bit mono, little-endian) at the level, `sample * level / 100`: unchanged at 100, silence at 0."""
        level = self._level
        if level >= FULL_VOLUME:
            return pcm
        if level <= 0:
            return bytes(len(pcm))
        samples = array("h", pcm[: len(pcm) - len(pcm) % 2])
        if sys.byteorder == "big":
            samples.byteswap()
        scaled = array("h", [int(sample * level / FULL_VOLUME) for sample in samples])
        if sys.byteorder == "big":
            scaled.byteswap()
        return scaled.tobytes()

    def tool(self) -> Tool:
        """The built-in tool `volume`, offered by every device that plays audio."""
        return Tool(ToolSpec(VOLUME, DESCRIPTION, PARAMETERS, Risk.WRITE), self._call)

    async def _call(self, arguments: dict[str, Any]) -> str:
        match arguments["change"]:  # the arguments fit PARAMETERS already; `level` counts with `set` only
            case "up":
                level = self.set(self._level + STEP)
            case "down":
                level = self.set(self._level - STEP)
            case _ if "level" in arguments:
                level = self.set(arguments["level"])
            case _:
                raise ValueError("invalid arguments: set needs a level")
        return f"The volume is now {level}."
