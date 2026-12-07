"""Waking, rules W1 to W7 of `nestor.satellite/1`, held by the gate between the microphone and the audio connection:
a room that says numbered frames (a frame of value 0 is silence), a word heard late, a voice activity that hears
anything louder than silence, and the messages the gate sends."""

import asyncio
from array import array
from collections.abc import AsyncGenerator
from typing import Any

import pytest

from nestor_satellite import AUDIO_CAPTURE, SPEECH_ACTIVITY, AudioSource, SleepReason, wire
from nestor_satellite.i18n import Messages
from nestor_satellite.wake import Detection, VoiceActivity, WakeGate, WakeWord, Waking

WORD = 99  # the frame that ends the word
VOICE = array("h", [3000] * 960).tobytes()  # the core's voice, played on the device


def frame(value: int) -> bytes:
    return array("h", [value] * 960).tobytes()


def value(pcm: bytes) -> int:
    return array("h", pcm)[0]


class Room(AudioSource):
    """A microphone: what the room says, frame by frame, as it is said."""

    def __init__(self) -> None:
        self.said: asyncio.Queue[bytes] = asyncio.Queue()
        self.opened = self.closed = 0
        self.broken = False

    async def start(self) -> None:
        self.opened += 1

    async def close(self) -> None:
        self.closed += 1

    async def read(self) -> bytes:
        pcm = await self.said.get()
        if self.broken:
            raise OSError("unplugged")
        return pcm

    async def say(self, *values: int) -> None:
        for v in values:
            self.said.put_nowait(frame(v))
        async with asyncio.timeout(1):
            while not self.said.empty():
                await asyncio.sleep(0)
        await asyncio.sleep(0)  # the last frame heard


class Late(WakeWord):
    """Hears its word ten frames after it ended, as a real detector does."""

    delay_s = 0.24  # twelve frames

    def __init__(self) -> None:
        self.since: int | None = None

    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        if value(pcm) == WORD:
            self.since = 0
        elif self.since is not None:
            self.since += 1
            if self.since == 10:
                self.since = None
                return Detection("Hey Jarvis", 0.98)
        return None


class Loud(VoiceActivity):
    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        return value(pcm) != 0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Device:
    """The gate as a satellite holds it: what it sent (when linked), and what the body was shown."""

    def __init__(self, *, word: WakeWord | None = None, vad: VoiceActivity | None = None) -> None:
        self.room, self.clock = Room(), Clock()
        self.linked = True
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.shown: list[Waking] = []
        self.gate = WakeGate(self.room, word=word, vad=vad, send=self._send, changed=self.shown.append,
                             messages=Messages("en"), clock=self.clock)  # fmt: skip

    def _send(self, capability: str, message: dict[str, Any]) -> bool:
        if self.linked:
            self.sent.append((capability, message["type"], message["payload"]))
        return self.linked

    async def read(self, count: int) -> list[int]:
        """What the audio connection reads next: the value of each frame."""
        return [value(await asyncio.wait_for(self.gate.read(), 1.0)) for _ in range(count)]


def listened(device: Device) -> bool:
    """The core asks to listen (`intent.listen`): whether the microphone opened."""
    device.gate.handle(wire.ListenIntent())
    return device.gate.state is Waking.AWAKE


@pytest.fixture
async def device() -> AsyncGenerator[Device]:
    device = Device(word=Late(), vad=Loud())
    await device.gate.start()
    yield device
    await device.gate.close()


async def test_asleep_only_silence_goes_out_whatever_the_room_says(device: Device) -> None:
    await device.room.say(*range(1, 13))
    assert await device.read(3) == [0, 0, 0]
    assert device.gate.state is Waking.ASLEEP
    assert [kind for _, kind, _ in device.sent] == ["observation.speech.activity"], "it says people speak, no more"


async def test_its_word_wakes_it_at_once_and_a_sentence_in_one_breath_loses_nothing(device: Device) -> None:
    await device.room.say(3, WORD, *[0] * 8, 11, 12)  # "hey jarvis", a breath, "turn on": heard ten frames late
    assert device.sent[-1] == (AUDIO_CAPTURE, "observation.wake", {"by": "word", "word": "Hey Jarvis", "score": 0.98})
    assert device.shown == [Waking.AWAKE]
    await device.room.say(13, 14)  # "the lights", as the stream catches up
    sent = await device.read(11)
    assert sent == [3, WORD, 0, 0, 0, 0, 0, 11, 12, 13, 14], "from the word on, silence skipped but just before speech"
    for _ in range(7):  # in real time, one frame said, one frame sent
        await device.room.say(0)
        assert await device.read(1) == [0], "back to real time: nothing more is skipped"


async def test_a_manual_wake_sends_what_follows_never_what_came_before(device: Device) -> None:
    await device.room.say(5, 6)
    assert device.gate.wake()
    assert device.sent[-1] == (AUDIO_CAPTURE, "observation.wake", {"by": "manual"})
    await device.room.say(7, 8)
    assert await device.read(2) == [7, 8]
    assert device.gate.wake(), "already awake"
    assert [kind for _, kind, _ in device.sent].count("observation.wake") == 1


async def test_without_a_link_or_an_audio_connection_nothing_wakes_it() -> None:
    device = Device(word=Late())
    assert not device.gate.wake(), "no audio connection: nothing would carry the microphone"
    await device.gate.start()
    device.linked = False
    assert not device.gate.wake()
    await device.room.say(WORD, 1, 2, 3)
    assert (device.gate.state, device.shown) == (Waking.ASLEEP, [])
    assert await device.read(1) == [0]
    await device.gate.close()


async def test_a_device_with_no_trigger_sends_its_microphone_only_right_after_the_cores_question() -> None:
    device = Device()
    await device.gate.start()
    await device.room.say(WORD, 4, 5, 6)
    assert await device.read(3) == [0, 0, 0]
    assert not listened(device), "nothing asked aloud"
    device.gate.played(VOICE)
    assert listened(device)
    await device.room.say(7)
    assert await device.read(1) == [7]
    assert device.sent == [], "the core opened it: nothing to tell"
    await device.gate.close()


async def test_awake_until_the_core_puts_it_to_sleep_and_its_word_again_changes_nothing(device: Device) -> None:
    device.gate.wake()
    await device.room.say(WORD, 1, 2)
    assert [kind for _, kind, _ in device.sent].count("observation.wake") == 1
    assert await device.read(3) == [WORD, 1, 2]
    waiting = asyncio.ensure_future(device.read(1))  # nothing new from the microphone yet
    await asyncio.sleep(0)
    device.gate.handle(wire.SleepIntent(SleepReason.ANSWERED))
    assert await waiting == [0], "a read waiting for the microphone goes back to silence"
    await device.room.say(3)
    assert await device.read(1) == [0]
    assert device.shown == [Waking.AWAKE, Waking.ASLEEP]


async def test_sleep_while_asleep_changes_nothing(device: Device) -> None:
    device.gate.handle(wire.SleepIntent(SleepReason.NO_SPEECH))
    assert (device.gate.state, device.shown, device.sent) == (Waking.ASLEEP, [], [])


async def test_a_person_cuts_it_off_and_the_core_is_told(device: Device) -> None:
    assert not device.gate.cancel(), "not awake"
    device.gate.wake()
    assert device.gate.cancel()
    assert device.sent[-1] == (AUDIO_CAPTURE, "observation.wake.cancelled", {})
    await device.room.say(4)
    assert await device.read(1) == [0]


async def test_losing_the_audio_puts_it_to_sleep_and_the_microphone_is_released(device: Device) -> None:
    device.gate.wake()
    await device.gate.close()
    assert (device.gate.state, device.shown, device.room.closed) == (Waking.ASLEEP, [Waking.AWAKE, Waking.ASLEEP], 1)
    assert not device.gate.wake()
    await device.gate.start()
    assert device.gate.wake(), "the next audio connection opens it again"


async def test_a_microphone_that_stops_puts_it_to_sleep(caplog: pytest.LogCaptureFixture) -> None:
    device = Device()
    await device.gate.start()
    device.gate.wake()
    device.room.broken = True
    await device.room.say(1)
    assert device.gate.state is Waking.ASLEEP
    assert "The microphone stopped (unplugged)" in caplog.text
    assert not device.gate.wake()
    await device.gate.close()


async def test_the_core_opens_listening_only_right_after_its_voice_was_played(device: Device) -> None:
    assert not listened(device), "no voice played"
    device.gate.played(bytes(1920))
    assert not listened(device), "silence is not its voice"
    device.gate.played(VOICE)
    device.clock.now += 3.5
    assert not listened(device), "too long ago"
    device.gate.played(VOICE)
    device.clock.now += 2.9
    assert listened(device)
    assert "observation.wake" not in [kind for _, kind, _ in device.sent], "the core asked: nothing to tell it"
    await device.room.say(8)
    assert await device.read(1) == [8]


async def test_a_muted_microphone_wins_over_everything(device: Device) -> None:
    device.gate.wake()
    device.gate.played(VOICE)
    device.gate.mute()
    assert device.sent[-1] == (AUDIO_CAPTURE, "observation.wake.cancelled", {}), "awake, it was cut off"
    await device.room.say(WORD, 1, 2, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5, 5)
    assert not device.gate.wake()
    assert not listened(device)
    assert await device.read(2) == [0, 0]
    await device.gate.close()
    await device.gate.start()
    assert not device.gate.wake(), "muted until a person unmutes it"
    device.gate.mute()
    device.gate.unmute()
    device.gate.unmute()
    assert device.gate.wake()
    assert device.shown == [Waking.AWAKE, Waking.MUTED, Waking.ASLEEP, Waking.AWAKE]
    kinds = [kind for _, kind, _ in device.sent]
    assert "observation.speech.activity" not in kinds, "a muted microphone is not even listened to"


async def test_asleep_it_says_when_people_speak_once_it_lasts(device: Device) -> None:
    await device.room.say(*[4] * 9, 0, *[4] * 10)  # a word, a breath, then speech that lasts 0.2 s
    await device.room.say(*[0] * 40, 4, *[0] * 49)  # a short sound in 0.8 s, then silence: still speaking
    await device.room.say(0)  # one second of silence
    activity = [payload for capability, _, payload in device.sent if capability == SPEECH_ACTIVITY]
    assert activity == [{"active": True}, {"active": False}]


async def test_awake_it_says_nothing_of_the_room_the_core_hears_it() -> None:
    device = Device(vad=Loud())
    await device.gate.start()
    device.gate.wake()
    await device.room.say(*[4] * 20)
    assert [kind for _, kind, _ in device.sent] == ["observation.wake"]
    await device.gate.close()
