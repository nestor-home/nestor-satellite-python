"""Waking, rules W1 to W6 of `nestor.satellite/1`: the microphone goes to the core only between a trigger and the end
the core decides, whatever the driver does. `WakeGate` stands between the microphone and the audio connection:

- W1. Asleep, only silence goes out. The microphone still feeds the device's own detection (its `WakeWord`, its
  `VoiceActivity`); what it heard lives in a short ring in memory, never sent nor written.
- W2. It wakes on its word (`by: word`) or on `wake()` (a button, a touch, its program); with neither, never. With a
  `VoiceActivity`, its word counts only if speech was heard in the second before it (`WORD_AFTER_SPEECH_S`): a word is
  spoken, and a detector scoring high on a noise, music or silence does not wake it.
- W3. On waking it sends `observation.wake` and its microphone at once, never waiting for the core: woken by its word,
  first the word whole (what it heard for the detector's `span_s`: where a word ends cannot be told from when it is
  detected, so the word is sent and the core takes it off the start of what it hears), skipping its silent frames until
  the stream is back to real time (to the voice activity's own delay: `ONSET`).
- W4. Awake until `intent.sleep`, `cancel()` (`observation.wake.cancelled`), or the loss of the link or of the audio.
  Its word said again while awake changes nothing.
- W5. `intent.listen` wakes it only if it played the core's voice in the last 3 s: it confirms with
  `observation.wake` (`by: listen`) and sends its microphone at once; otherwise it sends nothing (the ack only).
- W6. Asleep, with a `VoiceActivity`, it reports when people speak in the room (`observation.speech.activity`).
- W7. It listens for the household's word and its variants as the core last gave them, at its sensitivity
  (`listen_for`, see `nestor_satellite.wake_word`).

The microphone is open for the satellite's whole life (`run`), listened to on the device only; the audio connection
reads the gate once it is up (`read`, `close`), and a call reads it whole (`tap`). Woken while Nestor cannot be
reached, the device says so itself (`unreachable`) and stays asleep.

Ports here need nothing; `nestor_satellite.detectors` implements them (the `wake` extra).
"""

import asyncio
import itertools
import logging
import math
import os
import time
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from nestor_satellite import wire
from nestor_satellite.audio import FRAME_S, AudioSource
from nestor_satellite.backoff import Backoff
from nestor_satellite.i18n import Messages
from nestor_satellite.protocol import AUDIO_CAPTURE, SPEECH_ACTIVITY, WakeBy

logger = logging.getLogger(__name__)

DETECTION_RATE = 16_000  # what the detectors hear: the microphone is resampled to it once, for both
LISTEN_AFTER_S = 3.0  # W5: how recently the core's voice must have been played for `intent.listen` to open
BACKLOG_S = 5.0  # awake, what waits for the audio connection at most (the oldest is dropped)
SPEECH_ON_S = 0.2  # W6: speech this long before saying people speak
SPEECH_OFF_S = 1.0  # and silence this long before saying they stopped
ONSET = 5  # frames a voice activity may take to tell speech began (Silero: 2): never skipped before speech
WORD_AFTER_SPEECH_S = 1.0  # W2: a detection counts only within this long after speech (longer than any word's delay)
VOICED_PEAK = 256  # a frame of the core's voice louder than this (of 32767) is its voice, not silence


class Waking(StrEnum):
    """Where the microphone stands: the satellite tells the body it is engaged by the voice while awake."""

    ASLEEP = "asleep"  # only silence goes out; it listens for its word on the device
    AWAKE = "awake"  # the microphone goes to the core


@dataclass(frozen=True, slots=True)
class Detection:
    word: str  # as people say it, e.g. "Hey Jarvis": 1 to 64 characters
    score: float  # how sure, from 0 to 1


class WakeWord(ABC):
    """Listens for a word in the microphone's frames, on the device."""

    span_s: float = 0.0  # how far before its detection its word may begin: that much audio is sent first (W3)

    @abstractmethod
    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        """The next 20 ms of the microphone (16-bit mono PCM, at `DETECTION_RATE` in a satellite); the word if it just
        ended. Returns at once."""

    def reset(self) -> None:
        """Forget what was heard: the device fell asleep, could not wake, opened its microphone again or got it back
        from a call."""
        return None


@dataclass(frozen=True, slots=True)
class ModelFile:
    """A model trained for a word, on the disk once its SHA-256 matched: `format` names what can run it."""

    format: str
    path: Path


@dataclass(frozen=True, slots=True)
class WakeSpec:
    """What to listen for: the word as people say it ("Nestor", "hey Nestor"), its other written spellings
    (`variants`, e.g. "Ritchie" for "Richie"), how easily it wakes (`sensitivity`, 0 to 1: higher wakes more easily,
    and more often by mistake) and the model trained for it, if any."""

    word: str
    variants: tuple[str, ...] = ()
    sensitivity: float = 0.5
    model: ModelFile | None = None

    def __post_init__(self) -> None:
        if not all(0 < len(word) <= wire.WORD_MAX for word in (self.word, *self.variants)):
            raise ValueError(f"a wake word and its variants hold 1 to {wire.WORD_MAX} characters")
        if len(self.variants) > wire.VARIANTS_MAX or len(set(self.variants)) != len(self.variants):
            raise ValueError(f"a wake word has at most {wire.VARIANTS_MAX} distinct variants")
        if not 0 <= self.sensitivity <= 1:
            raise ValueError("a wake word's sensitivity is from 0 to 1")


type Engine = Callable[[WakeSpec], WakeWord]  # builds what listens; may take a while, raises when it cannot


class WakeEngines:
    """What can listen for a word on the device: `keywords`, any word at once by keyword spotting, and an engine per
    model format (`models`), for a model trained for that word. Engines are called off the event loop."""

    def __init__(self, keywords: Engine, models: Mapping[str, Engine] | None = None) -> None:
        self.keywords = keywords
        self.models = dict(models or {})


def cache_dir() -> Path:
    """Where the SDK keeps what it downloads: `$XDG_CACHE_HOME/nestor-satellite`, else `~/.cache/nestor-satellite`."""
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "nestor-satellite"


class VoiceActivity(ABC):
    """Tells speech from silence in the microphone's frames, on the device."""

    @abstractmethod
    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        """Whether someone speaks in these 20 ms (16-bit mono PCM, as `WakeWord.hear`). Returns at once."""

    def reset(self) -> None:
        """Forget what was heard (as `WakeWord.reset`)."""
        return None


type Send = Callable[[str, dict[str, Any]], bool]  # a message needing a capability; False when it cannot go
type Changed = Callable[[Waking], None]  # returns at once
type Unreachable = Callable[[], None]  # woken without a core to send to; returns at once
type Resample = Callable[[bytes, int], bytes]  # the next chunk at a rate, brought to `DETECTION_RATE`


@dataclass(slots=True)
class _Heard:
    pcm: bytes
    speech: bool | None  # None: no voice activity to tell


def _keep(heard: deque[_Heard], frame: _Heard) -> None:
    """Add a frame; speech heard now began a little earlier than the voice activity could tell (its onset)."""
    if frame.speech:
        for earlier in itertools.islice(reversed(heard), ONSET):
            earlier.speech = True
    heard.append(frame)


class WakeGate(AudioSource):
    """The microphone as the audio connection reads it: silence asleep, the microphone awake. Its first `read` and its
    `close` follow the audio connection; the state outlives it."""

    def __init__(
        self,
        microphone: AudioSource,
        *,
        word: WakeWord | None,
        vad: VoiceActivity | None,
        send: Send,
        changed: Changed,
        messages: Messages,
        unreachable: Unreachable,
        resample: Resample | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.sample_rate = microphone.sample_rate
        self._microphone, self._word, self._vad = microphone, word, vad
        self._send, self._changed, self._messages, self._clock = send, changed, messages, clock
        self._unreachable = unreachable
        self._resample = resample  # without it, the detectors hear the microphone's own rate
        self._state = Waking.ASLEEP
        self._ring: deque[_Heard] = deque(maxlen=0)  # what was heard since a word may have begun (W1, W3)
        self._pending: deque[_Heard] = deque(maxlen=round(BACKLOG_S / FRAME_S))  # awake, not yet read
        self._arrived = asyncio.Event()
        self._hearing = False  # the microphone is open and read
        self._connected = False  # an audio connection reads the gate
        self._taps: set[_Tap] = set()  # calls, which hear the microphone whole (`tap`)
        self._played_at: float | None = None
        self._speaking, self._streak = False, 0  # W6: what was said of the room, and for how long it differs
        self._since_speech = math.inf  # asleep, frames since the voice activity last heard speech (W2)
        self.listen_for(word)

    @property
    def state(self) -> Waking:
        return self._state

    @property
    def open(self) -> bool:
        """Whether a wake reaches the core: the microphone heard, an audio connection to send it on."""
        return self._hearing and self._connected

    async def run(self, backoff_s: tuple[float, float] = (0.5, 30.0)) -> None:
        """For the satellite's life: the microphone open and listened to, opened again with a growing delay when it
        fails (asleep meanwhile)."""
        backoff = Backoff(backoff_s)
        while True:
            try:
                async for _ in self._listen():
                    backoff.reset()  # it hears: a later failure starts over from the shortest delay
            except Exception as error:
                failure = str(error) or type(error).__name__
                delay = backoff.next()
                logger.warning("%s", self._messages("microphone-failed", error=failure, seconds=round(delay, 2)))
                await asyncio.sleep(delay)

    async def _listen(self) -> AsyncIterator[None]:
        """The microphone open, each frame heard; asleep and closed when it fails or the satellite ends."""
        await self._microphone.start()
        self._hearing = True
        self._forget()
        try:
            while True:
                self._hear(await self._microphone.read())
                yield
        finally:
            self._hearing = False
            self.sleep()
            self._quiet()
            await self._microphone.close()

    def listen_for(self, word: WakeWord | None) -> None:
        """Listen for this word from now on (W7), or for none; nothing heard before carries over."""
        self._word = word
        self._ring = deque(maxlen=math.ceil(word.span_s / FRAME_S) if word is not None else 0)
        self._forget()

    def linked(self) -> None:
        """A new link: the core knows nothing yet of people speaking in the room (W6)."""
        self._speaking, self._streak = False, 0

    async def close(self) -> None:
        """The audio connection ended: asleep (W4)."""
        self._connected = False
        self.sleep()

    def tap(self) -> AudioSource:
        """The microphone whole, for a call a person opened: nothing is listened to for waking meanwhile."""
        return _Tap(self)

    async def read(self) -> bytes:
        self._connected = True  # read once the audio connection is up, never while it is negotiated
        while self._state is Waking.AWAKE:
            while len(self._pending) > ONSET and self._pending[0].speech is False:
                self._pending.popleft()  # behind real time: silence is skipped, down to what is not told yet (W3)
            if self._pending:
                return self._pending.popleft().pcm
            self._arrived.clear()
            await self._arrived.wait()
        return bytes(self.frame_bytes)  # W1

    def wake(self) -> bool:
        """A manual action (W2): whether it is awake now."""
        return self._state is Waking.AWAKE or self._wake(wire.wake(WakeBy.MANUAL), [])

    def cancel(self) -> bool:
        """A person cut it off while awake (W4): whether it was. The core's last words no longer open it (W5)."""
        if self._state is not Waking.AWAKE:
            return False
        self._played_at = None
        self._send(AUDIO_CAPTURE, wire.wake_cancelled())
        self._set(Waking.ASLEEP)
        return True

    def sleep(self) -> None:
        """`intent.sleep` (W4); already asleep, nothing changes."""
        if self._state is Waking.AWAKE:
            self._set(Waking.ASLEEP)

    def handle(self, intent: wire.WakeIntent) -> None:
        """An intent of the link: `intent.sleep`, or `intent.listen` (W5), which wakes it only if it is asleep and
        just played the core's voice: confirmed by `observation.wake` (`by: listen`), the core counts it awake on it."""
        if isinstance(intent, wire.SleepIntent):
            self.sleep()
        elif (
            self._state is Waking.ASLEEP
            and self.open
            and self._played_at is not None
            and self._clock() - self._played_at <= LISTEN_AFTER_S
            and self._send(AUDIO_CAPTURE, wire.wake(WakeBy.LISTEN))
        ):
            self._set(Waking.AWAKE)

    def played(self, pcm: bytes) -> None:
        """The core's audio, as it is played: `intent.listen` opens while its voice plays and up to 3 s after (W5)."""
        samples = memoryview(pcm).cast("h")
        if samples and max(max(samples), -min(samples)) > VOICED_PEAK:
            self._played_at = self._clock()

    def _hear(self, pcm: bytes) -> None:
        for tap in self._taps:
            tap.offer(pcm)
        if self._taps:
            return  # in a call, the call has the microphone: nothing is listened to for waking
        rate = self.sample_rate if self._resample is None else DETECTION_RATE
        detected = pcm if self._resample is None else self._resample(pcm, self.sample_rate)  # once, for both detectors
        speech = self._vad.speech(detected, rate) if self._vad is not None else None
        heard = _Heard(pcm, speech)
        if self._state is Waking.AWAKE:
            _keep(self._pending, heard)
            self._arrived.set()
            return
        _keep(self._ring, heard)
        if speech is not None:
            self._activity(speech)
            self._since_speech = 0 if speech else self._since_speech + 1
        if self._word is None or (found := self._word.hear(detected, rate)) is None:
            return
        if speech is not None and self._since_speech * FRAME_S > WORD_AFTER_SPEECH_S:
            logger.debug("%s heard without speech before it (score %s): not a wake", found.word, found.score)
            return
        self._wake(wire.wake(WakeBy.WORD, found.word, found.score), list(self._ring))

    def _wake(self, message: dict[str, Any], backlog: list[_Heard]) -> bool:
        """Asleep, a trigger (W2)."""
        if self._taps:
            logger.warning("%s", self._messages("wake-in-call"))
            return False
        if not self._hearing:
            return False  # the microphone failed: the log says so
        if not self._connected or not self._send(AUDIO_CAPTURE, message):
            self._forget()  # heard once: the word starts over
            self._unreachable()  # nobody to wake for: the device says so, and sleeps on
            return False
        self._set(Waking.AWAKE)
        self._pending.extend(backlog)
        return True

    def _activity(self, speech: bool) -> None:
        """W6: what the room does, said once it lasts."""
        if speech == self._speaking:
            self._streak = 0
            return
        self._streak += 1
        if self._streak >= round((SPEECH_ON_S if speech else SPEECH_OFF_S) / FRAME_S) and self._send(
            SPEECH_ACTIVITY, wire.speech_activity(speech)
        ):
            self._speaking, self._streak = speech, 0  # what the core was told

    def _quiet(self) -> None:
        """The microphone closed: nobody is heard speaking any more (W6)."""
        if self._speaking:
            self._send(SPEECH_ACTIVITY, wire.speech_activity(False))
        self._speaking, self._streak = False, 0

    def _set(self, state: Waking) -> None:
        """Falling asleep, what was heard is forgotten; waking, the voice activity keeps what it heard: the words right
        after the wake word are speech it has begun to hear, and a fresh one would tell them late."""
        if state is self._state:
            return
        self._state = state
        if state is Waking.ASLEEP:
            self._forget()
        else:
            self._pending.clear()
            # Awake, the core hears the room itself: it forgets what it was told.
            self._speaking, self._streak = False, 0
        self._arrived.set()  # a read waiting for the microphone goes back to silence
        self._changed(state)

    def _joined(self, tap: "_Tap") -> None:
        """A call took the microphone: the voice stepped aside for it."""
        if not self._hearing:
            raise OSError("the microphone is not open")
        self.sleep()
        self._taps.add(tap)

    def _left(self, tap: "_Tap") -> None:
        """A call ended: nothing heard before it carries over to the next wake."""
        self._taps.discard(tap)
        self._forget()

    def _forget(self) -> None:
        """Nothing heard before carries over to what comes next: the ring, the backlog, the detectors' state."""
        self._ring.clear()
        self._pending.clear()
        self._since_speech = math.inf
        for detector in (self._word, self._vad):
            if detector is not None:
                detector.reset()


class _Tap(AudioSource):
    """The microphone as a call hears it: every frame, from `start` to `close`."""

    def __init__(self, gate: WakeGate) -> None:
        self.sample_rate = gate.sample_rate
        self._gate = gate
        self._heard: asyncio.Queue[bytes] = asyncio.Queue(maxsize=round(BACKLOG_S / FRAME_S))

    async def start(self) -> None:
        self._gate._joined(self)

    async def close(self) -> None:
        self._gate._left(self)

    def offer(self, pcm: bytes) -> None:
        if self._heard.full():
            self._heard.get_nowait()  # nobody reads: keep the freshest
        self._heard.put_nowait(pcm)

    async def read(self) -> bytes:
        return await self._heard.get()
