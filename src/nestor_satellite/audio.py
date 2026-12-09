"""Audio in and out of a satellite: 16-bit mono PCM, whatever the hardware.

`AudioSource` gives 20 ms chunks to send to the core (the microphone); `AudioSink` plays what the
core says (the speaker). `nestor_satellite.devices` implements both with PortAudio; the doubles
here serve tests and devices without one or the other. They travel over WebRTC
(`nestor_satellite.webrtc`, the `voice` extra); these ports need nothing.
"""

import asyncio
import time
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nestor_satellite.volume import Volume

FRAME_S = 0.02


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
    """The speaker's one way in, for everything played on it (the core's voice, a call, the recorded voice, a chime):
    one write at a time, so a sound inserted between two frames is played whole, never cut into another's audio; and
    everything at the device's `volume`."""

    def __init__(self, sink: AudioSink, volume: "Volume") -> None:
        self.sample_rate = sink.sample_rate
        self._sink, self._volume = sink, volume
        self._lock = asyncio.Lock()  # held for one write, never for a whole stream
        self._inserted: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        await self._sink.start()

    async def close(self) -> None:
        for task in self._inserted:
            task.cancel()
        await asyncio.gather(*self._inserted, return_exceptions=True)
        await self._sink.close()

    async def write(self, pcm: bytes) -> None:
        async with self._lock:
            await self._sink.write(self._volume.apply(pcm))

    def insert(self, pcm: bytes) -> None:
        """Play `pcm` whole, between two frames of whatever is playing; returns at once."""
        task = asyncio.get_running_loop().create_task(self.write(pcm))
        self._inserted.add(task)
        task.add_done_callback(self._inserted.discard)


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
