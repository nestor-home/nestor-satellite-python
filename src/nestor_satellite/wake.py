"""Waking, rules W1 to W7 of `nestor.satellite/1`: the microphone goes to the core only between a trigger and the end
the core decides, whatever the driver does. `WakeGate` stands between the microphone and the audio connection:

- W1. Asleep, only silence goes out. The microphone still feeds the device's own detection (its `WakeWord`, its
  `VoiceActivity`); what it heard lives in a short ring in memory, never sent nor written.
- W2. It wakes on its word (`by: word`) or on `wake()` (a button, a touch, its program); with neither, never.
- W3. On waking it sends `observation.wake` and its microphone at once, never waiting for the core: first what it heard
  since the end of the word (the detection's delay), skipping its silent frames until the stream is back to real time
  (to the voice activity's own delay: `ONSET`).
- W4. Awake until `intent.sleep`, `cancel()` (`observation.wake.cancelled`), or the loss of the link or of the audio.
  Its word said again while awake changes nothing.
- W5. `intent.listen` wakes it only if it played the core's voice in the last 3 s.
- W6. Muted, nothing wakes it.
- W7. Asleep, with a `VoiceActivity`, it reports when people speak in the room (`observation.speech.activity`).

Ports here need nothing; `nestor_satellite.detectors` implements them (the `wake` extra).
"""

import asyncio
import logging
import math
import time
from abc import ABC, abstractmethod
from array import array
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from nestor_satellite import wire
from nestor_satellite.audio import FRAME_S, AudioSource
from nestor_satellite.i18n import Messages
from nestor_satellite.protocol import AUDIO_CAPTURE, SPEECH_ACTIVITY, WakeBy

logger = logging.getLogger(__name__)

LISTEN_AFTER_S = 3.0  # W5: how recently the core's voice must have been played for `intent.listen` to open
BACKLOG_S = 5.0  # awake, what waits for the audio connection at most (the oldest is dropped)
SPEECH_ON_S = 0.2  # W7: speech this long before saying people speak
SPEECH_OFF_S = 1.0  # and silence this long before saying they stopped
ONSET = 5  # frames a voice activity may take to tell speech began (Silero: 3): never skipped before speech
VOICED_PEAK = 256  # a frame of the core's voice louder than this (of 32767) is its voice, not silence


class Waking(StrEnum):
    """Where the microphone stands, for the body to show it."""

    ASLEEP = "asleep"  # only silence goes out; it listens for its word on the device
    AWAKE = "awake"  # the microphone goes to the core
    MUTED = "muted"  # a person cut the microphone: nothing wakes it


@dataclass(frozen=True, slots=True)
class Detection:
    word: str  # as people say it, e.g. "Hey Jarvis": 1 to 64 characters
    score: float  # how sure, from 0 to 1


class WakeWord(ABC):
    """Listens for a word in the microphone's frames, on the device."""

    delay_s: float = 0.0  # how long after the end of its word it may detect it: that much audio is sent first (W3)

    @abstractmethod
    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        """The next 20 ms of the microphone (16-bit mono PCM); the word if it just ended. Returns at once."""

    def reset(self) -> None:
        """Forget what was heard: the device woke, fell asleep or opened its microphone again."""
        return None


class VoiceActivity(ABC):
    """Tells speech from silence in the microphone's frames, on the device."""

    @abstractmethod
    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        """Whether someone speaks in these 20 ms (16-bit mono PCM). Returns at once."""

    def reset(self) -> None:
        """Forget what was heard (as `WakeWord.reset`)."""
        return None


type Send = Callable[[str, dict[str, Any]], bool]  # a message needing a capability; False when it cannot go
type Changed = Callable[[Waking], None]  # returns at once


@dataclass(slots=True)
class _Heard:
    pcm: bytes
    speech: bool | None  # None: no voice activity to tell


def _keep(heard: deque[_Heard], frame: _Heard) -> None:
    """Add a frame; speech heard now began a little earlier than the voice activity could tell (its onset)."""
    if frame.speech:
        for earlier in list(heard)[-ONSET:]:
            earlier.speech = True
    heard.append(frame)


class WakeGate(AudioSource):
    """The microphone as the audio connection reads it: silence asleep, the microphone awake. Opened and closed with
    each audio connection (`start`, `close`); its state, muted included, outlives them."""

    def __init__(
        self,
        microphone: AudioSource,
        *,
        word: WakeWord | None,
        vad: VoiceActivity | None,
        send: Send,
        changed: Changed,
        messages: Messages,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.sample_rate = microphone.sample_rate
        self._microphone, self._word, self._vad = microphone, word, vad
        self._send, self._changed, self._messages, self._clock = send, changed, messages, clock
        self.state = Waking.ASLEEP
        lookback = math.ceil(word.delay_s / FRAME_S) if word is not None else 0
        self._ring: deque[_Heard] = deque(maxlen=lookback)  # what was heard since a word may have ended (W1)
        self._pending: deque[_Heard] = deque(maxlen=round(BACKLOG_S / FRAME_S))  # awake, not yet read
        self._arrived = asyncio.Event()
        self._listening: asyncio.Task[None] | None = None
        self._played_at: float | None = None
        self._speaking, self._streak = False, 0  # W7: what was said of the room, and for how long it differs

    @property
    def open(self) -> bool:
        return self._listening is not None

    async def start(self) -> None:
        await self._microphone.start()
        self._forget()
        self._speaking, self._streak = False, 0
        self._listening = asyncio.ensure_future(self._listen())

    async def close(self) -> None:
        """The audio connection ended: asleep (W4), the microphone closed."""
        listening, self._listening = self._listening, None
        if listening is not None:
            listening.cancel()
            await asyncio.gather(listening, return_exceptions=True)
        if self.state is Waking.AWAKE:
            self._set(Waking.ASLEEP)
        await self._microphone.close()

    async def read(self) -> bytes:
        while self.state is Waking.AWAKE:
            while len(self._pending) > ONSET and self._pending[0].speech is False:
                self._pending.popleft()  # behind real time: silence is skipped, down to what is not told yet (W3)
            if self._pending:
                return self._pending.popleft().pcm
            self._arrived.clear()
            await self._arrived.wait()
        return bytes(self.frame_bytes)  # W1

    def wake(self) -> bool:
        """A manual action (W2): whether it is awake now."""
        return self.state is Waking.AWAKE or self._wake(wire.wake(WakeBy.MANUAL), [])

    def cancel(self) -> bool:
        """A person cut it off while awake (W4): whether it was."""
        if self.state is not Waking.AWAKE:
            return False
        self._send(AUDIO_CAPTURE, wire.wake_cancelled())
        self._set(Waking.ASLEEP)
        return True

    def mute(self) -> None:
        """W6: nothing wakes it until `unmute`; awake, it is cut off."""
        if self.state is Waking.AWAKE:
            self._send(AUDIO_CAPTURE, wire.wake_cancelled())
        self._set(Waking.MUTED)

    def unmute(self) -> None:
        if self.state is Waking.MUTED:
            self._set(Waking.ASLEEP)

    def asked(self) -> bool:
        """`intent.listen` (W5): awake only if it is asleep and has just played the core's voice."""
        recent = self._played_at is not None and self._clock() - self._played_at <= LISTEN_AFTER_S
        if self.state is not Waking.ASLEEP or not self.open or not recent:
            return False
        self._set(Waking.AWAKE)
        return True

    def sleep(self) -> None:
        """`intent.sleep` (W4); already asleep or muted, nothing changes."""
        if self.state is Waking.AWAKE:
            self._set(Waking.ASLEEP)

    def handle(self, intent: wire.WakeIntent) -> None:
        """An intent of the link: `intent.listen` or `intent.sleep`."""
        if isinstance(intent, wire.ListenIntent):
            self.asked()
        else:
            self.sleep()

    def played(self, pcm: bytes) -> None:
        """The core's audio, as it is played: `intent.listen` opens while its voice plays and up to 3 s after (W5)."""
        samples = array("h", pcm)
        if samples and max(max(samples), -min(samples)) > VOICED_PEAK:
            self._played_at = self._clock()

    async def _listen(self) -> None:
        try:
            while True:
                self._hear(await self._microphone.read())
        except Exception as error:  # the microphone is gone: asleep until the next connection opens it again
            logger.warning("%s", self._messages("microphone-failed", error=str(error) or type(error).__name__))
            self._listening = None
            self.sleep()

    def _hear(self, pcm: bytes) -> None:
        if self.state is Waking.MUTED:
            return  # W6: not even listened to
        speech = self._vad.speech(pcm, self.sample_rate) if self._vad is not None else None
        heard = _Heard(pcm, speech)
        if self.state is Waking.AWAKE:
            _keep(self._pending, heard)
            self._arrived.set()
            return
        _keep(self._ring, heard)
        if speech is not None:
            self._activity(speech)
        if self._word is not None and (found := self._word.hear(pcm, self.sample_rate)) is not None:
            self._wake(wire.wake(WakeBy.WORD, found.word, found.score), list(self._ring))

    def _wake(self, message: dict[str, Any], backlog: list[_Heard]) -> bool:
        if self.state is not Waking.ASLEEP or not self.open or not self._send(AUDIO_CAPTURE, message):
            return False  # W2, W6; and nobody to wake for without the link
        self._set(Waking.AWAKE)
        self._pending.extend(backlog)
        return True

    def _activity(self, speech: bool) -> None:
        """W7: what the room does, said once it lasts."""
        if speech == self._speaking:
            self._streak = 0
            return
        self._streak += 1
        if self._streak >= round((SPEECH_ON_S if speech else SPEECH_OFF_S) / FRAME_S):
            self._speaking, self._streak = speech, 0
            self._send(SPEECH_ACTIVITY, wire.speech_activity(speech))

    def _set(self, state: Waking) -> None:
        if state is self.state:
            return
        self.state = state
        self._forget()
        self._arrived.set()  # a read waiting for the microphone goes back to silence
        self._changed(state)

    def _forget(self) -> None:
        """Nothing heard before carries over to what comes next: the ring, the backlog, the detectors' state."""
        self._ring.clear()
        self._pending.clear()
        for detector in (self._word, self._vad):
            if detector is not None:
                detector.reset()
