"""Waking, rules W1 to W6 of `nestor.satellite/1`, held by the gate between the microphone and the audio connection:
a room that says numbered frames (a frame of value 0 is silence), a word heard late, a voice activity that hears
anything louder than silence, and the messages the gate sends."""

import asyncio
import contextlib
from array import array
from collections.abc import AsyncGenerator
from typing import Any

import pytest

from nestor_satellite import AUDIO_CAPTURE, SPEECH_ACTIVITY, AudioSource, wire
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
    """Hears its word ten frames after it ended, as a real detector does, within the twelve frames it may take."""

    delay_s = 0.24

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

    def reset(self) -> None:
        self.since = None


class Loud(VoiceActivity):
    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        return value(pcm) != 0


class Speech(VoiceActivity):
    """Hears people in frames below the word's: the frame that ends the word is a sound mistaken for it, not speech."""

    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        return 0 < value(pcm) < WORD


class Warming(VoiceActivity):
    """Hears anything louder than silence, but only once it has heard eight frames since it was reset: a model fresh
    in the middle of a sentence needs that much (Silero took up to 11 frames on a recorded one)."""

    def __init__(self) -> None:
        self.heard = 0

    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        self.heard += 1
        return self.heard > 8 and value(pcm) != 0

    def reset(self) -> None:
        self.heard = 0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Device:
    """The gate as a satellite holds it: what it sent (when linked), what the body was shown, how often it said that
    Nestor cannot be reached."""

    def __init__(self, *, word: WakeWord | None = None, vad: VoiceActivity | None = None) -> None:
        self.room, self.clock = Room(), Clock()
        self.linked = True
        self.sent: list[tuple[str, str, dict[str, Any]]] = []
        self.shown: list[Waking] = []
        self.unreachable = 0
        self.gate = WakeGate(self.room, word=word, vad=vad, send=self._send, changed=self.shown.append,
                             messages=Messages("en"), unreachable=self._unreachable, clock=self.clock)  # fmt: skip

    def _send(self, capability: str, message: dict[str, Any]) -> bool:
        if self.linked:
            self.sent.append((capability, message["type"], message["payload"]))
        return self.linked

    def _unreachable(self) -> None:
        self.unreachable += 1

    async def read(self, count: int) -> list[int]:
        """What the audio connection reads next: the value of each frame."""
        return [value(await asyncio.wait_for(self.gate.read(), 1.0)) for _ in range(count)]


@contextlib.asynccontextmanager
async def running(
    *, word: WakeWord | None = None, vad: VoiceActivity | None = None, connected: bool = True
) -> AsyncGenerator[Device]:
    """A device whose microphone is open for its life, with an audio connection to the core when `connected`."""
    device = Device(word=word, vad=vad)
    hearing = asyncio.create_task(device.gate.run((0.01, 0.05)))
    await asyncio.sleep(0)  # the microphone opened
    if connected:
        await device.read(1)  # an audio connection reads the gate
    try:
        yield device
    finally:
        hearing.cancel()
        await asyncio.gather(hearing, return_exceptions=True)


def listened(device: Device) -> bool:
    """The core asks to listen (`intent.listen`): whether the microphone opened."""
    device.gate.handle(wire.ListenIntent())
    return device.gate.state is Waking.AWAKE


@pytest.fixture
async def device() -> AsyncGenerator[Device]:
    async with running(word=Late(), vad=Loud()) as device:
        yield device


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


async def test_a_command_said_without_a_breath_after_its_word_loses_nothing() -> None:
    async with running(word=Late(), vad=Warming()) as device:
        await device.room.say(*[0] * 10, 3, WORD, *range(11, 31))  # "hey jarvis turn on the lights", in one go
        assert await device.read(22) == [3, WORD, *range(11, 31)], "the voice activity still hears the sentence"


async def test_a_manual_wake_sends_what_follows_never_what_came_before(device: Device) -> None:
    await device.room.say(5, 6)
    assert device.gate.wake()
    assert device.sent[-1] == (AUDIO_CAPTURE, "observation.wake", {"by": "manual"})
    await device.room.say(7, 8)
    assert await device.read(2) == [7, 8]
    assert device.gate.wake(), "already awake"
    assert [kind for _, kind, _ in device.sent].count("observation.wake") == 1


@pytest.mark.parametrize("linked", [True, False], ids=["no audio connection", "no link"])
async def test_woken_while_nestor_cannot_be_reached_it_says_so_and_sleeps_on(linked: bool) -> None:
    async with running(word=Late(), connected=not linked) as device:
        device.linked = linked
        assert not device.gate.wake()
        await device.room.say(WORD, *[1] * 12)  # its word, then the room goes on
        assert (device.unreachable, device.gate.state, device.shown, device.sent) == (2, Waking.ASLEEP, [], [])
        assert await device.read(1) == [0]


@pytest.mark.parametrize(
    ("room", "wakes"),
    [([0] * 60, False), ([4, *[0] * 59], False), ([0] * 30 + [4] + [0] * 29, True)],
    ids=["after silence", "more than a second after speech", "right after speech"],
)
async def test_its_word_wakes_it_only_right_after_speech_never_on_a_sound_alone(room: list[int], wakes: bool) -> None:
    async with running(word=Late(), vad=Speech()) as device:
        await device.room.say(*room, WORD, *[0] * 12)  # heard ten frames after the sound that ends it
        assert (device.gate.state is Waking.AWAKE) is wakes
        assert any(kind == "observation.wake" for _, kind, _ in device.sent) is wakes


async def test_a_device_with_no_trigger_sends_its_microphone_only_right_after_the_cores_question() -> None:
    async with running() as device:
        await device.room.say(WORD, 4, 5, 6)
        assert await device.read(3) == [0, 0, 0]
        assert not listened(device), "nothing asked aloud"
        device.gate.played(VOICE)
        assert listened(device)
        await device.room.say(7)
        assert await device.read(1) == [7]
        assert device.sent == [(AUDIO_CAPTURE, "observation.wake", {"by": "listen"})], "it confirms, once"


async def test_awake_until_the_core_puts_it_to_sleep_and_its_word_again_changes_nothing(device: Device) -> None:
    device.gate.wake()
    await device.room.say(WORD, 1, 2)
    assert [kind for _, kind, _ in device.sent].count("observation.wake") == 1
    assert await device.read(3) == [WORD, 1, 2]
    waiting = asyncio.ensure_future(device.read(1))  # nothing new from the microphone yet
    await asyncio.sleep(0)
    device.gate.handle(wire.SleepIntent())
    assert await waiting == [0], "a read waiting for the microphone goes back to silence"
    await device.room.say(3)
    assert await device.read(1) == [0]
    assert device.shown == [Waking.AWAKE, Waking.ASLEEP]


async def test_sleep_while_asleep_changes_nothing(device: Device) -> None:
    device.gate.handle(wire.SleepIntent())
    assert (device.gate.state, device.shown, device.sent) == (Waking.ASLEEP, [], [])


async def test_a_person_cuts_it_off_and_the_core_is_told(device: Device) -> None:
    assert not device.gate.cancel(), "not awake"
    device.gate.wake()
    assert device.gate.cancel()
    assert device.sent[-1] == (AUDIO_CAPTURE, "observation.wake.cancelled", {})
    await device.room.say(4)
    assert await device.read(1) == [0]


async def test_losing_the_audio_puts_it_to_sleep_and_it_listens_for_its_word_on(device: Device) -> None:
    device.gate.wake()
    await device.gate.close()
    assert (device.gate.state, device.shown, device.room.closed) == (Waking.ASLEEP, [Waking.AWAKE, Waking.ASLEEP], 0)
    await device.read(1)
    assert device.gate.wake(), "the next audio connection carries it again"


async def test_a_microphone_that_fails_puts_it_to_sleep_and_is_opened_again(caplog: pytest.LogCaptureFixture) -> None:
    async with running() as device:
        device.gate.wake()
        device.room.broken = True
        await device.room.say(1)
        assert device.gate.state is Waking.ASLEEP
        assert "The microphone failed (unplugged)" in caplog.text
        assert not device.gate.wake(), "nothing heard meanwhile"
        device.room.broken = False
        async with asyncio.timeout(1):
            while not device.gate.wake():
                await asyncio.sleep(0.01)
        assert (device.room.opened, device.room.closed) == (2, 1)
    assert device.room.closed == 2, "released at the end of the satellite's life"


async def test_a_call_hears_the_microphone_whole_and_nothing_wakes_it_meanwhile(
    device: Device, caplog: pytest.LogCaptureFixture
) -> None:
    device.gate.wake()
    call = device.gate.tap()
    await call.start()
    assert device.gate.state is Waking.ASLEEP, "the voice stepped aside"
    await device.room.say(WORD, *[1] * 12)
    assert [value(await call.read()) for _ in range(3)] == [WORD, 1, 1]
    assert not device.gate.wake()
    assert "a call has the microphone" in caplog.text
    assert device.unreachable == 0, "busy in a call, not unreachable"
    await call.close()
    await device.room.say(WORD, *[1] * 12)
    assert device.gate.state is Waking.AWAKE


async def test_the_core_opens_listening_only_right_after_its_voice_was_played(device: Device) -> None:
    assert not listened(device), "no voice played"
    device.gate.played(bytes(1920))
    assert not listened(device), "silence is not its voice"
    device.gate.played(VOICE)
    device.clock.now += 3.5
    assert not listened(device), "too long ago"
    device.gate.played(VOICE)
    device.clock.now += 2.9
    assert [payload for _, kind, payload in device.sent if kind == "observation.wake"] == [], "ignored: nothing sent"
    assert listened(device)
    assert [payload for _, kind, payload in device.sent if kind == "observation.wake"] == [{"by": "listen"}]
    assert listened(device), "already awake"
    assert len([kind for _, kind, _ in device.sent if kind == "observation.wake"]) == 1, "confirmed once"
    await device.room.say(8)
    assert await device.read(1) == [8]


async def test_asleep_it_says_when_people_speak_once_it_lasts(device: Device) -> None:
    await device.room.say(*[4] * 9, 0, *[4] * 10)  # a word, a breath, then speech that lasts 0.2 s
    await device.room.say(*[0] * 40, 4, *[0] * 49)  # a short sound in 0.8 s, then silence: still speaking
    await device.room.say(0)  # one second of silence
    activity = [payload for capability, _, payload in device.sent if capability == SPEECH_ACTIVITY]
    assert activity == [{"active": True}, {"active": False}]


async def test_awake_it_says_nothing_of_the_room_the_core_hears_it() -> None:
    async with running(vad=Loud()) as device:
        device.gate.wake()
        await device.room.say(*[4] * 20)
        assert [kind for _, kind, _ in device.sent] == ["observation.wake"]


async def test_nothing_heard_before_a_call_carries_over_to_after_it(device: Device) -> None:
    await device.room.say(WORD, 1, 1, 1, 1)  # its word, not yet detected
    call = device.gate.tap()
    await call.start()
    await device.room.say(1, 1)
    await call.close()
    await device.room.say(*[1] * 8)
    assert device.gate.state is Waking.ASLEEP
    assert "observation.wake" not in [kind for _, kind, _ in device.sent]


async def test_cut_off_by_a_person_the_cores_last_words_do_not_open_it_again(device: Device) -> None:
    device.gate.wake()
    device.gate.played(VOICE)
    assert device.gate.cancel()
    assert not listened(device), "the person cut it off: the core cannot reopen it (W5)"
    device.gate.played(VOICE)
    assert listened(device), "a new question can"


async def test_a_microphone_that_opens_but_fails_at_once_is_retried_ever_later(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with running() as device:
        device.room.broken = True
        for _ in range(3):
            await device.room.say(1)
            async with asyncio.timeout(1):
                while device.room.opened <= device.room.closed:
                    await asyncio.sleep(0.005)
    assert "trying again in 0.04 s" in caplog.text, "the delay grows"


async def test_when_the_microphone_closes_people_are_no_longer_heard_speaking() -> None:
    async with running(vad=Loud()) as device:
        await device.room.say(*[4] * 12)
        device.room.broken = True
        await device.room.say(4)
        activity = [payload for capability, _, payload in device.sent if capability == SPEECH_ACTIVITY]
        assert activity == [{"active": True}, {"active": False}]


async def test_a_wake_while_the_audio_connection_is_negotiated_is_one_nestor_cannot_hear() -> None:
    async with running(connected=False) as device:
        await device.gate.start()  # offered, not yet connected
        assert not device.gate.wake()
        assert (device.unreachable, device.sent) == (1, [])
        await device.read(1)
        assert device.gate.wake()


async def test_after_a_wake_and_on_a_new_link_people_still_speaking_are_said_to_speak(device: Device) -> None:
    await device.room.say(*[4] * 12)
    device.gate.wake()
    device.gate.handle(wire.SleepIntent())  # awake, the core forgot what it was told of the room
    await device.room.say(*[4] * 12)
    device.gate.linked()  # a new link: the core knows nothing yet
    await device.room.say(*[4] * 12)
    activity = [payload for capability, _, payload in device.sent if capability == SPEECH_ACTIVITY]
    assert activity == [{"active": True}] * 3


async def test_a_speech_the_core_could_not_be_told_is_told_once_it_can(device: Device) -> None:
    device.linked = False
    await device.room.say(*[4] * 12)
    device.linked = True
    await device.room.say(4)
    activity = [payload for capability, _, payload in device.sent if capability == SPEECH_ACTIVITY]
    assert activity == [{"active": True}]


async def test_a_call_cannot_take_a_microphone_that_is_not_open() -> None:
    device = Device()
    with pytest.raises(OSError, match="not open"):
        await device.gate.tap().start()
