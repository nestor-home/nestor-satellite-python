"""What the conformance suite does not see: how a satellite is configured, what its manifest claims,
observation rules, a core that cannot be reached or cannot pair it, and how the link behaves when the
core closes it."""

import asyncio
import contextlib
import logging
import sys
import wave
from array import array
from collections.abc import AsyncGenerator
from importlib.resources import files
from pathlib import Path
from typing import Any

import httpx
import pytest
from nestor.modules.satellites import SleepReason
from nestor.modules.satellites import wire as server

from nestor_satellite import (
    ACKNOWLEDGE,
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    EXPRESSION,
    IDENTIFY,
    PAIRING_CODE,
    PAIRING_URI,
    PERSON_DETECTION,
    SPEECH_ACTIVITY,
    TEXT_DISPLAY,
    TEXT_INPUT,
    TOOLS,
    VIDEO_CAPTURE,
    Attention,
    Body,
    Camera,
    CapabilityNotAllowed,
    Detection,
    Device,
    Display,
    EnrollmentOutcome,
    Frame,
    InvalidEnrollment,
    Manifest,
    Meaning,
    PairingFailed,
    PairingMethod,
    RecordingSink,
    Satellite,
    SilenceSource,
    TokenStore,
    Use,
    VoiceActivity,
    WakeEngines,
    WakeSpec,
    WakeWord,
    wire,
)

from .core import Core, Session
from .room import Hum
from .turn import Turn

DEVICE = Device("capteur-entree", "esp32", "entree")
URI = "nestor+https://nestor.example.org/proxy/?code=K7QF-2M9X"


class Screen(Display):
    def show(self, text: str, code: str | None = None) -> None: ...

    def clear(self) -> None: ...


class Quiet(VoiceActivity):
    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        return False


def satellite(tmp_path: Path, *capabilities: str, core: str | None = "http://127.0.0.1:9", **options: Any) -> Satellite:
    options.setdefault("environ", {})
    return Satellite(core, Manifest.of(DEVICE, *capabilities), tokens=TokenStore(tmp_path / "t.json"), **options)


def test_a_satellite_without_screen_or_voice_can_only_be_provisioned(tmp_path: Path) -> None:
    assert satellite(tmp_path).manifest.pairing_methods == (PairingMethod.PROVISIONING,)


class Lens(Camera):
    async def read(self) -> Frame:
        return Frame(1, 1, b"\xff")


def test_its_pairing_methods_follow_from_its_outputs_and_inputs(tmp_path: Path) -> None:
    every = satellite(tmp_path, display=Screen(), voice=print, camera=Lens(), enrolls_by=[PairingMethod.INPUT])
    assert every.manifest.pairing_methods == tuple(PairingMethod)
    spoken = satellite(tmp_path, voice=print)
    assert spoken.manifest.pairing_methods == (PairingMethod.SPEECH, PairingMethod.PROVISIONING)


def test_a_speaker_without_a_screen_says_its_code_with_the_sdks_voice(tmp_path: Path) -> None:
    speaker = satellite(tmp_path, sink=RecordingSink())
    assert speaker.manifest.pairing_methods == (PairingMethod.SPEECH, PairingMethod.PROVISIONING)


@pytest.mark.parametrize(
    "options", [{}, {"sink": RecordingSink(), "display": Screen()}], ids=["no speaker", "a screen"]
)
def test_without_a_speaker_or_with_a_screen_the_code_is_not_spoken(tmp_path: Path, options: dict[str, Any]) -> None:
    assert PairingMethod.SPEECH not in satellite(tmp_path, **options).manifest.pairing_methods


@pytest.mark.parametrize(
    ("options", "declared"),
    [
        ({}, set()),
        ({"text_display": lambda _text, _final: None}, {TEXT_DISPLAY}),
        ({"text_input": True}, {TEXT_INPUT}),
        ({"source": SilenceSource()}, {AUDIO_CAPTURE}),
        ({"sink": RecordingSink()}, {AUDIO_PLAYBACK, ACKNOWLEDGE, TOOLS}),
        ({"source": SilenceSource(), "vad": Quiet()}, {AUDIO_CAPTURE, SPEECH_ACTIVITY}),
    ],
    ids=["nothing", "a text display", "typing", "a microphone", "a speaker", "a voice activity"],
)
def test_text_and_audio_capabilities_follow_from_what_the_satellite_is_given(
    tmp_path: Path, options: dict[str, Any], declared: set[str]
) -> None:
    assert satellite(tmp_path, IDENTIFY, **options).manifest.names == declared | {IDENTIFY}


@pytest.mark.parametrize(
    "claimed", [TEXT_DISPLAY, TEXT_INPUT, AUDIO_CAPTURE, AUDIO_PLAYBACK, SPEECH_ACTIVITY, ACKNOWLEDGE]
)
def test_a_manifest_cannot_claim_text_or_audio_the_satellite_was_not_given(tmp_path: Path, claimed: str) -> None:
    with pytest.raises(ValueError, match="follow from what the satellite is given"):
        satellite(tmp_path, claimed)


def test_a_qr_code_is_declared_only_with_a_camera_to_read_it(tmp_path: Path) -> None:
    for method in (PairingMethod.QR, PairingMethod.DISPLAY):
        with pytest.raises(ValueError, match="enrolls_by"):
            satellite(tmp_path, enrolls_by=[method])
    assert PairingMethod.QR not in satellite(tmp_path, enrolls_by=[PairingMethod.INPUT]).manifest.pairing_methods


def test_a_camera_without_the_qr_reader_films_but_offers_no_qr_pairing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "zxingcpp", None)  # the `qr` extra is not installed
    filming = satellite(tmp_path, camera=Lens())
    assert PairingMethod.QR not in filming.manifest.pairing_methods, "it could not read the code it offers"
    assert VIDEO_CAPTURE in {c.name for c in filming.manifest.capabilities}


def test_a_pairing_uri_in_the_environment_says_where_the_core_is(tmp_path: Path) -> None:
    headless = satellite(tmp_path, core=None, environ={PAIRING_URI: URI})
    assert headless.core == "https://nestor.example.org/proxy"
    assert satellite(tmp_path, environ={PAIRING_URI: URI}).core == "http://127.0.0.1:9", "an explicit address wins"


def test_an_enrollment_code_alone_needs_the_cores_address(tmp_path: Path) -> None:
    assert satellite(tmp_path, environ={PAIRING_CODE: "K7QF2M9X"}).core == "http://127.0.0.1:9"
    with pytest.raises(ValueError, match="NESTOR_PAIRING_URI"):
        satellite(tmp_path, core=None, environ={PAIRING_CODE: "K7QF2M9X"})


def test_a_misconfigured_enrollment_fails_at_once_naming_where_it_came_from(tmp_path: Path) -> None:
    with pytest.raises(InvalidEnrollment, match="NESTOR_PAIRING_URI n'est ni"):
        satellite(tmp_path, environ={PAIRING_URI: "http://nestor.local/?code=K7QF2M9X", "LANG": "fr_FR.UTF-8"})
    with pytest.raises(InvalidEnrollment, match="enrollment is not"):
        satellite(tmp_path, enrollment="hello", environ={PAIRING_URI: URI})


async def test_a_code_can_only_be_handed_in_the_way_the_satellite_declared(tmp_path: Path) -> None:
    sensor = satellite(tmp_path, enrolls_by=[PairingMethod.INPUT])
    with pytest.raises(ValueError, match="enrollment methods"):
        await sensor.enroll("K7QF2M9X", method=PairingMethod.QR)
    with pytest.raises(ValueError, match="enrollment methods"):
        await sensor.enroll("K7QF2M9X", method=PairingMethod.DISPLAY)


async def test_what_is_not_an_enrollment_code_is_said_so(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    sensor = satellite(tmp_path, enrolls_by=[PairingMethod.INPUT])
    assert await sensor.enroll("hello") is EnrollmentOutcome.INVALID
    assert "This is not an enrollment code." in caplog.text


async def test_a_paired_satellite_has_nothing_to_enroll(tmp_path: Path) -> None:
    sensor = satellite(tmp_path, enrolls_by=[PairingMethod.INPUT])
    sensor.tokens.save(sensor.core, DEVICE.id, "nst1_paired")
    assert await sensor.enroll(URI) is EnrollmentOutcome.NOT_PENDING


def test_an_observation_needs_its_capability_declared(tmp_path: Path) -> None:
    with pytest.raises(CapabilityNotAllowed):
        satellite(tmp_path, IDENTIFY).person_detected(1, 0.9)
    assert satellite(tmp_path, PERSON_DETECTION).person_detected(1, 0.9) is False, "not connected: nothing is queued"


def test_typed_text_needs_typing_given_and_allowed(tmp_path: Path) -> None:
    with pytest.raises(CapabilityNotAllowed):
        satellite(tmp_path).send_text("Bonjour")
    keyboard = satellite(tmp_path, text_input=True)
    assert keyboard.send_text("Bonjour") is False, "not connected: nothing is queued"
    keyboard.welcome = wire.Welcome(DEVICE.id, "entree", frozenset())
    with pytest.raises(CapabilityNotAllowed):
        keyboard.send_text("Bonjour")


def test_an_observation_the_household_did_not_allow_is_refused(tmp_path: Path) -> None:
    sensor = satellite(tmp_path, PERSON_DETECTION, IDENTIFY)
    sensor.welcome = wire.Welcome(DEVICE.id, "entree", frozenset({IDENTIFY}))
    with pytest.raises(CapabilityNotAllowed):
        sensor.person_detected(1, 0.9)


def recorded(path: str) -> bytes:
    """A clip of the SDK's recorded voice (16 kHz)."""
    with files("nestor_satellite").joinpath("voice", path).open("rb") as file, wave.open(file) as clip:
        return clip.readframes(clip.getnframes())


UNREACHABLE_FR = recorded("fr/je-n-arrive-pas-a-joindre-nestor-pour-le-moment.wav")


class CountingSource(SilenceSource):
    def __init__(self) -> None:
        super().__init__()
        self.opened = self.closed = 0

    async def start(self) -> None:
        self.opened += 1

    async def close(self) -> None:
        self.closed += 1


class CountingSink(RecordingSink):
    def __init__(self) -> None:
        super().__init__()
        self.opened = self.closed = 0

    async def start(self) -> None:
        self.opened += 1

    async def close(self) -> None:
        self.closed += 1


async def test_an_unreachable_core_is_retried_until_cancelled_and_audio_is_released(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source, sink = CountingSource(), CountingSink()
    sink.sample_rate = 16_000  # the clips' own rate
    speaker = satellite(tmp_path, source=source, sink=sink, display=Screen(), backoff_s=(0.01, 0.05), locale="fr")
    running = asyncio.create_task(speaker.run())
    async with asyncio.timeout(10):
        while caplog.text.count("La liaison avec Nestor a échoué") < 3:
            await asyncio.sleep(0.01)
    assert not running.done(), "a core that is down is not a reason to stop"
    assert not speaker.wake(), "woken, it cannot reach Nestor"
    async with asyncio.timeout(10):
        while len(sink.played) < len(UNREACHABLE_FR):
            await asyncio.sleep(0.01)
    assert bytes(sink.played) == UNREACHABLE_FR, "it says so itself, in its language"
    assert speaker.engaged == set()
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert (sink.opened, sink.closed) == (1, 1)
    assert (source.opened, source.closed) == (1, 1), "the microphone, open for the satellite's life to hear its word"
    assert "Pairing code" not in caplog.text


async def test_a_core_that_cannot_pair_this_device_stops_it_and_audio_is_released(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.ERROR)
    answer = {"error": "protocol_unsupported", "detail": "the device speaks nestor.satellite/1, this core only /2"}
    sink = CountingSink()
    sensor = satellite(tmp_path, sink=sink, display=Screen(),
                       transport=httpx.MockTransport(lambda _request: httpx.Response(422, json=answer)))  # fmt: skip
    with pytest.raises(PairingFailed, match="update the device or Nestor"):
        await sensor.run()
    assert (sink.opened, sink.closed) == (1, 1)
    assert "does not speak this device's protocol version" in caplog.text


async def test_a_code_typed_on_a_waiting_satellite_pairs_it(tmp_path: Path) -> None:
    from nestor.modules.satellites import PairingMethod as ServerMethod

    from .test_pairing import Core as PairingCore

    core = PairingCore()
    screen = Screen()
    keypad = satellite(tmp_path, core="http://nestor.local:8471", transport=core, display=screen,
                       enrolls_by=[PairingMethod.INPUT], poll_s=0.02, backoff_s=(5.0, 5.0))  # fmt: skip
    running = asyncio.create_task(keypad.run())
    while not core.service.pending():
        await asyncio.sleep(0.01)
    started = await core.service.start_addition(ServerMethod.INPUT)
    assert started.code is not None
    try:
        assert await keypad.enroll(started.code.lower()) is EnrollmentOutcome.ACCEPTED
        while keypad.tokens.load(keypad.core, DEVICE.id) is None:
            await asyncio.sleep(0.01)
    finally:
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running
    [paired] = core.service.satellites()
    assert paired.id == DEVICE.id


# The link, against the server's gateway on a local port.


class LinkWatcher(Body):
    """A body that notes when the link comes up and goes down."""

    def __init__(self) -> None:
        self.links: list[bool] = []

    def connected(self, up: bool) -> None:
        self.links.append(up)


@contextlib.asynccontextmanager
async def running(device: Satellite) -> AsyncGenerator[asyncio.Task[None]]:
    task = asyncio.create_task(device.run())
    try:
        yield task
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def linked(core: Core, tmp_path: Path, uri: str | None, *capabilities: str, **options: Any) -> Satellite:
    options.setdefault("backoff_s", (0.05, 0.2))
    return satellite(tmp_path, *capabilities, core=core.url, enrollment=uri, poll_s=0.05, **options)


async def test_text_goes_both_ways_over_the_link(tmp_path: Path) -> None:
    shown: list[tuple[str, bool]] = []
    body = LinkWatcher()
    async with Core().serving() as core:
        uri = await core.enrollment()
        device = linked(core, tmp_path, uri, IDENTIFY, body=body, text_input=True,
                        text_display=lambda text, final: shown.append((text, final)))  # fmt: skip
        async with running(device):
            link = await core.next_link()
            assert link.allowed == {TEXT_INPUT, TEXT_DISPLAY, IDENTIFY}
            while device.welcome is None:
                await asyncio.sleep(0.01)
            assert device.welcome.room == DEVICE.room and body.links == [True]

            await link.send(server.TextIntent(text="Je regarde…", final=False), id="t-1")
            await link.send(server.TextIntent(text="Il fait 19 °C."), id="t-2")
            assert [(await link.next())["payload"] for _ in range(2)] == [{"of": "t-1"}, {"of": "t-2"}]
            assert shown == [("Je regarde…", False), ("Il fait 19 °C.", True)]

            assert device.send_text("Allume la lumière du salon") is True
            typed = server.decode(await link.next()).message
            assert typed == server.TextInput(text="Allume la lumière du salon")
        assert body.links == [True, False]


async def test_a_refused_token_is_forgotten_and_the_device_pairs_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async with Core().serving() as core:
        uri = await core.enrollment()
        device = linked(core, tmp_path, uri)
        device.tokens.save(core.url, DEVICE.id, "nst1_from-another-life")
        async with running(device):
            await core.next_link()
            assert device.tokens.load(core.url, DEVICE.id) != "nst1_from-another-life"
    assert "Nestor no longer knows this device" in caplog.text


async def test_a_link_replaced_by_a_newer_one_stops(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async with Core().serving() as core:
        uri = await core.enrollment()
        first = linked(core, tmp_path, uri)
        async with running(first) as task:
            await core.next_link()
            second = linked(core, tmp_path, None)  # the same device, started twice
            async with running(second):
                await core.next_link()
                async with asyncio.timeout(5):
                    await task  # returns: the newer link is the current one
    assert "took over" in caplog.text


@pytest.mark.parametrize(
    ("code", "said"),
    [(1001, ""), (4400, "refused this device's greeting")],
    ids=["stopping", "off contract"],
)
async def test_a_link_the_core_closes_is_opened_again_with_the_same_token(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, code: int, said: str
) -> None:
    async with Core().serving() as core:
        device = linked(core, tmp_path, await core.enrollment())
        async with running(device):
            link = await core.next_link()
            token = device.tokens.load(core.url, DEVICE.id)
            await link.close(code)
            again = await core.next_link()
            assert again.satellite.id == DEVICE.id
            assert device.tokens.load(core.url, DEVICE.id) == token
    assert said in caplog.text


async def test_a_device_allowed_no_audio_offers_none(tmp_path: Path) -> None:
    async with Core().serving() as core:
        uri = await core.enrollment(capabilities=[IDENTIFY])
        device = linked(core, tmp_path, uri, IDENTIFY, source=SilenceSource(), sink=RecordingSink())
        async with running(device):
            link = await core.next_link()
            assert link.allowed == {IDENTIFY}
            await asyncio.sleep(0.5)
    assert core.audio_offers == 0


async def test_failed_audio_is_offered_again_and_a_refused_token_pairs_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = CountingSource()
    async with Core().serving() as core:  # this core has no voice: it refuses every offer (403)
        device = linked(core, tmp_path, await core.enrollment(), source=source, sink=RecordingSink(), display=Screen())
        async with running(device):
            link = await core.next_link()
            assert link.allowed == {AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, TOOLS}
            async with asyncio.timeout(10):
                while core.audio_offers < 2:
                    await asyncio.sleep(0.02)
            assert "Audio with Nestor failed" in caplog.text
            await core.service.revoke(DEVICE.id)
            async with asyncio.timeout(10):
                while not core.service.pending():  # 401 on the next offer: it asks for a device code
                    await asyncio.sleep(0.02)
    assert source.opened == source.closed == 1, "the microphone, open for the satellite's life, not for each offer"
    assert "Nestor no longer knows this device" in caplog.text


async def test_a_microphone_that_cannot_open_leaves_no_connection_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    from nestor_satellite import webrtc

    class Refused(SilenceSource):
        async def start(self) -> None:
            raise OSError("the microphone is busy")

    peers: list[object] = []
    monkeypatch.setattr(webrtc, "RTCPeerConnection", lambda *args, **kwargs: peers.append(args) or None)
    async with httpx.AsyncClient(base_url="http://core") as http:
        with pytest.raises(OSError, match="busy"):
            await webrtc.WebRtcAudio().connect(http, "enceinte", "nst1_x", ice=(), source=Refused(), sink=None)
    assert not peers, "no peer connection is opened for a microphone that failed"


async def test_the_voice_takes_the_cores_new_servers_once_at_rest_never_while_awake(tmp_path: Path) -> None:
    """R1: the voice through the welcome's servers, even with an address aiortc cannot read among them; given new ones
    while awake, it keeps its connection until it sleeps, then offers again through them; given new ones at rest, it
    offers again at once."""
    async with Turn({"1:enceinte": "first", "2:enceinte": "second", "3:enceinte": "third"}).serving() as turn:
        relay = f"turn:127.0.0.1:{turn.port}?transport=udp"
        unread = "turn:[::1]:3478"  # IPv6: left aside, not the servers with it

        def servers(username: str, credential: str) -> list[dict[str, Any]]:
            return [{"urls": [unread, relay], "username": username, "credential": credential}]

        async with Core(voice=True, ice=servers("1:enceinte", "first")).serving() as core:
            assert core.voice is not None
            device = linked(core, tmp_path, await core.enrollment([AUDIO_CAPTURE, AUDIO_PLAYBACK]),
                            source=SilenceSource(), sink=RecordingSink(), display=Screen())  # fmt: skip
            async with running(device):
                link = await core.next_link()
                first = await core.voice.next()
                assert turn.authenticated == ["1:enceinte"], "through the welcome's server"
                await first.frames("audio", 1)  # up: the device can wake
                assert device.wake()
                await link.send_raw("intent.ice", {"servers": servers("2:enceinte", "second")}, "ice-1")
                assert (await link.next_of("ack"))["payload"] == {"of": "ice-1"}
                await asyncio.sleep(0.3)
                assert first.connection.connectionState == "connected", "awake: never during a conversation"
                await link.send(server.SleepIntent(reason=SleepReason.ENDED), id="sleep-1")
                second = await core.voice.next()
                await first.ended()
                assert turn.authenticated == ["1:enceinte", "2:enceinte"], "asleep: through the new servers"
                await second.frames("audio", 1)
                await link.send_raw("intent.ice", {"servers": servers("3:enceinte", "third")}, "ice-2")
                await core.voice.next()
                await second.ended()
                assert turn.authenticated[-1] == "3:enceinte", "at rest: through the newest at once"
                assert core.audio_offers == 3


# Waking (W1 to W5) through the satellite: what reaches the core's audio, the link's messages, what the body is shown.


class Engaged(Body):
    def __init__(self) -> None:
        self.sets: list[frozenset[Use]] = []

    def engaged(self, uses: frozenset[Use]) -> None:
        self.sets.append(uses)


async def heard(session: Session, loud: bool, frames: int = 100) -> bool:
    """Whether the core hears the room (`loud`) or silence from the device within its next `frames`."""
    for _ in range(frames):
        [received] = await session.frames("audio", 1)
        if bool(abs(received.to_ndarray()).max() > 1000) is loud:
            return True
    return False


async def test_the_microphone_reaches_the_core_only_between_a_wake_and_the_cores_sleep(tmp_path: Path) -> None:
    body = Engaged()
    async with Core(voice=True).serving() as core:
        device = linked(core, tmp_path, await core.enrollment(), source=Hum(), sink=RecordingSink(),
                        display=Screen(), body=body)  # fmt: skip
        async with running(device):
            link = await core.next_link()
            assert core.voice is not None
            session = await core.voice.next()
            assert not await heard(session, loud=True, frames=50), "asleep: silence only (W1)"
            assert device.wake()
            assert (await link.next_of("observation.wake"))["payload"] == {"by": "manual"}
            assert await heard(session, loud=True), "awake: the room (W3)"
            await link.send(server.SleepIntent(reason=SleepReason.ENDED), id="sleep-1")
            assert (await link.next_of("ack"))["payload"] == {"of": "sleep-1"}
            assert await heard(session, loud=False)
            assert not await heard(session, loud=True, frames=25), "asleep again (W4)"
            await link.send(server.ListenIntent(), id="listen-1")
            assert (await link.next_of("ack"))["payload"] == {"of": "listen-1"}
            assert device.engaged == set(), "the core said nothing aloud: it cannot open the microphone (W5)"
            core.voice.talking = True  # a question, played on the device
            await asyncio.sleep(0.5)
            core.voice.talking = False
            await link.send(server.ListenIntent(), id="listen-2")
            assert (await link.next_of("observation.wake"))["payload"] == {"by": "listen"}, "it confirms (W5)"
            assert await heard(session, loud=True), "right after its question, the core listens (W5)"
            assert device.cancel()
            assert (await link.next_of("observation.wake.cancelled"))["payload"] == {}
            assert device.wake()
            await link.close(1001)
            async with asyncio.timeout(5):
                while device.engaged:
                    await asyncio.sleep(0.01)
    awake, asleep = {Use.VOICE}, set()
    assert body.sets == [awake, asleep, awake, asleep, awake, asleep], "the link lost: asleep (W4)"


class Attending(Body):
    def __init__(self) -> None:
        self.shown: list[object] = []

    def attention(self, attention: Attention) -> None:
        self.shown.append(attention)

    def engaged(self, uses: frozenset[Use]) -> None:
        self.shown.append(uses)


async def test_each_wake_starts_at_a_glance_and_the_core_turns_it_into_a_conversation(tmp_path: Path) -> None:
    body = Attending()
    async with Core(voice=True).serving() as core:
        device = linked(core, tmp_path, await core.enrollment(), source=Hum(), sink=RecordingSink(),
                        display=Screen(), body=body)  # fmt: skip
        async with running(device):
            link = await core.next_link()
            assert core.voice is not None
            await (await core.voice.next()).frames("audio", 1)  # the audio connection reads the microphone
            for wake in range(2):
                assert device.wake()
                await link.next_of("observation.wake")
                for again in range(2):
                    await link.send_raw("intent.attention", {"attention": "conversation"}, f"talk-{wake}-{again}")
                    await link.next_of("ack")
                await link.send(server.SleepIntent(reason=SleepReason.ENDED), id=f"sleep-{wake}")
                await link.next_of("ack")
            await link.send_raw("intent.attention", {"attention": "conversation"}, "asleep")
            assert (await link.next_of("ack"))["payload"] == {"of": "asleep"}
    once = [Attention.GLANCE, {Use.VOICE}, Attention.CONVERSATION, set()]
    assert body.shown == once * 2, "the glance before the voice engages it; a conversation once, and only awake"


@pytest.mark.parametrize("allowed", [True, False], ids=["a speaker allowed", "a speaker not allowed"])
async def test_a_sound_of_the_devices_own_plays_brought_to_the_speakers_rate(tmp_path: Path, allowed: bool) -> None:
    sink = RecordingSink(16_000)
    async with Core().serving() as core:
        uri = await core.enrollment([AUDIO_PLAYBACK] if allowed else [EXPRESSION])
        device = linked(core, tmp_path, uri, EXPRESSION, sink=sink, display=Screen())
        sound = array("h", [8000] * 1600).tobytes()  # 0.2 s at 8 kHz
        device.cue(sound, 8000)  # before the welcome: nothing says the household allows it
        async with running(device):
            await core.next_link()
            async with asyncio.timeout(5):
                while device.welcome is None:
                    await asyncio.sleep(0.01)
            device.cue(sound, 8000)
            await asyncio.sleep(0.5)
    played = array("h", bytes(sink.played))
    assert abs(sum(abs(s - 8000) < 800 for s in played) - 3200) < 100 if allowed else not any(played)


async def test_woken_where_nestor_does_not_take_its_microphone_it_does_not_claim_nestor_is_unreachable(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    sink = RecordingSink(16_000)
    async with Core(voice=True).serving() as core:
        uri = await core.enrollment([AUDIO_PLAYBACK])
        device = linked(core, tmp_path, uri, source=Hum(), sink=sink, display=Screen())
        async with running(device):
            await core.next_link()
            async with asyncio.timeout(5):
                while device.welcome is None:
                    await asyncio.sleep(0.01)
            assert not device.wake()
            await asyncio.sleep(0.3)
    assert "does not take this device's microphone" in caplog.text
    assert "cannot be reached" not in caplog.text
    assert not any(sink.played), "it says nothing aloud"


def test_a_device_that_can_show_an_acknowledgement_declares_it(tmp_path: Path) -> None:
    assert satellite(tmp_path, EXPRESSION).manifest.names == {EXPRESSION, ACKNOWLEDGE}, "a nod"
    assert ACKNOWLEDGE in satellite(tmp_path, sink=RecordingSink()).manifest.names, "a short sound"
    assert satellite(tmp_path, text_display=lambda *_: None).manifest.names == {TEXT_DISPLAY}, "nothing to show it"


class Showing(Body):
    def __init__(self) -> None:
        self.shown: list[Meaning] = []

    def acknowledge(self, meaning: Meaning) -> None:
        self.shown.append(meaning)


@pytest.mark.parametrize(
    ("allowed", "cues", "heard"),
    [([AUDIO_PLAYBACK], tuple(Meaning), list(Meaning)),
     ([AUDIO_PLAYBACK], (Meaning.DONE, Meaning.FAILED), [Meaning.DONE, Meaning.FAILED]),
     ([EXPRESSION], tuple(Meaning), [])],
    ids=["a speaker allowed", "a speaker silent while the assistant works", "a body only"],
)  # fmt: skip
async def test_each_acknowledgement_is_shown_by_the_body_and_heard_as_its_own_sound_on_a_speaker_allowed(
    tmp_path: Path, allowed: list[str], cues: tuple[Meaning, ...], heard: list[Meaning]
) -> None:
    sink, body = RecordingSink(16_000), Showing()
    async with Core().serving() as core:
        uri = await core.enrollment(allowed)
        device = linked(core, tmp_path, uri, EXPRESSION, sink=sink, cues=cues, display=Screen(), body=body)
        async with running(device):
            link = await core.next_link()
            for meaning in Meaning:
                await link.send_raw("intent.acknowledge", {"meaning": meaning}, meaning)
                assert (await link.next_of("ack"))["payload"] == {"of": meaning}
                await asyncio.sleep(0.5)
    assert body.shown == list(Meaning), "the body shows every meaning, sound or not"
    assert bytes(sink.played) == b"".join(recorded(f"{m}.wav") for m in heard), "never on a speaker not allowed"


@pytest.mark.parametrize("call", [False, True], ids=["while the core's voice plays", "during a call"])
async def test_a_cue_plays_whole_between_frames_of_the_cores_voice_and_never_over_a_call(
    tmp_path: Path, call: bool
) -> None:
    sink = RecordingSink(16_000)
    async with Core(voice=True).serving() as core:
        assert core.voice is not None
        uri = await core.enrollment([AUDIO_CAPTURE, AUDIO_PLAYBACK])
        device = linked(core, tmp_path, uri, source=SilenceSource(), sink=sink, display=Screen())
        async with running(device):
            link = await core.next_link()
            core.voice.talking = True  # it speaks: its frames keep coming
            if call:
                core.relay.opened.add("call-1")
                await link.send(server.MediaOpenIntent(session="call-1", video=False, audio=True, max_s=60))
                await link.next_of("ack")
                await core.relay.next()
            async with asyncio.timeout(10):
                while len(sink.played) < 16_000:  # half a second heard
                    await asyncio.sleep(0.02)
            await link.send_raw("intent.acknowledge", {"meaning": "done"}, "ok-1")
            assert (await link.next_of("ack"))["payload"] == {"of": "ok-1"}
            await asyncio.sleep(0.5)
    cue = recorded("done.wav")
    assert (cue in bytes(sink.played)) is not call, "whole, between two frames; never over a call"


def test_waking_needs_a_microphone_and_what_listens_on_the_device_listens_to_it(tmp_path: Path) -> None:
    with pytest.raises(CapabilityNotAllowed):
        satellite(tmp_path).wake()
    with pytest.raises(ValueError, match="give the microphone"):
        satellite(tmp_path, vad=Quiet())


async def test_both_detectors_hear_the_microphone_at_16_khz_whatever_its_rate(tmp_path: Path) -> None:
    heard: list[tuple[str, int, int]] = []

    class Word(WakeWord):
        def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
            heard.append(("word", len(pcm), sample_rate))
            return None

    class Activity(VoiceActivity):
        def speech(self, pcm: bytes, sample_rate: int) -> bool:
            heard.append(("vad", len(pcm), sample_rate))
            return False

    device = satellite(tmp_path, source=Hum(), sink=RecordingSink(), wake=WakeEngines(lambda _spec: Word()),
                       wake_word=WakeSpec("Richie"),
                       vad=Activity())  # 48 kHz  # fmt: skip
    async with running(device):
        async with asyncio.timeout(5):
            while len([kind for kind, _, _ in heard if kind == "word"]) < 20:
                await asyncio.sleep(0.01)
    assert {(rate, size) for _, size, rate in heard[5:]} == {(16_000, 640)}, "20 ms at 16 kHz, once the filter is full"
