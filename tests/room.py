"""A room where someone always speaks, for satellites under the server's conformance suite: after `intent.listen`,
the core expects sound, not silence (A1, W5)."""

from array import array

from nestor_satellite import SilenceSource

HUM = array("h", ([3000] * 50 + [-3000] * 50) * 9 + [3000] * 60).tobytes()  # 480 Hz at 48 kHz, 20 ms


class Hum(SilenceSource):
    """A microphone that hears a steady hum, in real time."""

    async def read(self) -> bytes:
        await super().read()
        return HUM
