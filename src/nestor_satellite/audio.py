"""Audio in and out of a satellite: 16-bit mono PCM, whatever the hardware.

`AudioSource` gives 20 ms chunks to send to the core (the microphone); `AudioSink` plays what the
core says (the speaker). `nestor_satellite.devices` implements both with PortAudio; the doubles
here serve tests and devices without one or the other. They travel over WebRTC
(`nestor_satellite.webrtc`, the `voice` extra); these ports need nothing.
"""

import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nestor_satellite.volume import Volume

FRAME_S = 0.02
AHEAD_S = 0.1  # how far ahead of real time a sound of the device's own is written: a stop is heard at once


class AudioSource(ABC):
    sample_rate: int = 48000

    @property
    def frame_bytes(self) -> int:
        return int(self.sample_rate * FRAME_S) * 2

    async def start(self) -> None:
        """Open the device; nothing to open by default."""
        return None

    async def close(self) -> None:
        return None

    @abstractmethod
    async def read(self) -> bytes:
        """The next 20 ms of audio (`frame_bytes` long); waits for it."""


class AudioSink(ABC):
    sample_rate: int = 48000

    async def start(self) -> None:
        """Open the device; nothing to open by default."""
        return None

    async def close(self) -> None:
        return None

    @abstractmethod
    async def write(self, pcm: bytes) -> None:
        """Play audio as it arrives; must not block for long."""


class Playback(AudioSink):
    """The speaker's one way in, for everything played on it (the core's voice, a call, the recorded voice, a cue):
    one write at a time, and everything at the device's `volume`. A cue plays between two frames of whatever plays,
    never cut into another's audio, until its end or the next cue, which cuts it."""

    def __init__(self, sink: AudioSink, volume: "Volume") -> None:
        self.sample_rate = sink.sample_rate
        self._sink, self._volume = sink, volume
        self._lock = asyncio.Lock()  # held for one write or one cue, never for a whole stream
        self._cue: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self._sink.start()

    async def close(self) -> None:
        if self._cue is not None:
            self._cue.cancel()
            await asyncio.gather(self._cue, return_exceptions=True)
        await self._sink.close()

    async def write(self, pcm: bytes) -> None:
        async with self._lock:
            await self._sink.write(self._volume.apply(pcm))

    def cue(self, pcm: bytes) -> None:
        """Play the short sound `pcm` between two frames of whatever is playing, cutting the cue before it if that one
        still sounds; returns at once."""
        if self._cue is not None:
            self._cue.cancel()
        self._cue = asyncio.get_running_loop().create_task(self._play(pcm))

    async def _play(self, pcm: bytes) -> None:
        async with self._lock:
            await paced(lambda piece: self._sink.write(self._volume.apply(piece)), (pcm,), self.sample_rate)


async def paced(
    write: Callable[[bytes], Awaitable[None]],
    sounds: Iterable[bytes],
    rate: int,
    *,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Write `sounds` (16-bit mono PCM at `rate`, one after the other) in 20 ms pieces, no more than `AHEAD_S` ahead of
    real time: cancelled, the rest is never heard."""
    loop = asyncio.get_running_loop()
    size = int(rate * FRAME_S) * 2
    started, played = loop.time(), 0
    for pcm in sounds:
        for at in range(0, len(pcm), size):
            piece = pcm[at : at + size]
            ahead = started + played / rate - loop.time()
            if ahead > AHEAD_S:
                await sleep(ahead - AHEAD_S)
            await write(piece)
            played += len(piece) // 2


class SilenceSource(AudioSource):
    """A microphone that hears nothing, in real time like any other: a device without one still sends a (silent)
    stream, the core's turn taking expects one."""

    def __init__(self) -> None:
        self._next: float | None = None  # when the next 20 ms are heard

    async def read(self) -> bytes:
        now = time.monotonic()
        self._next = max(self._next or now, now - FRAME_S) + FRAME_S
        await asyncio.sleep(self._next - now)
        return bytes(self.frame_bytes)


class RecordingSink(AudioSink):
    """Keeps what was played, e.g. to check a device received the core's voice."""

    def __init__(self, sample_rate: int = 48000) -> None:
        self.sample_rate = sample_rate
        self.played = bytearray()

    async def write(self, pcm: bytes) -> None:
        self.played += pcm
