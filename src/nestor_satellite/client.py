"""A satellite's life: pair once, then hold one link to the core, reconnecting when it drops.

    satellite = Satellite("http://nestor.local:8471", manifest, tokens=TokenStore("~/.config/me.json"),
                          body=MyBody(), text_display=screen.show, text_input=True)
    await satellite.run()

Pairing (see `pairing`): an enrollment code given here or in the environment (`NESTOR_PAIRING_URI`,
`NESTOR_PAIRING_CODE`) is sent at once; otherwise the device code is presented on the `display`,
said by the `voice` (a device with a speaker and no screen says it with the SDK's own recorded
voice, see `speech`), and always logged. `enroll` hands in a code typed meanwhile; a `camera` reads
the QR code of a pairing URI. The manifest's `pairing_methods` follow from what was given.

The link is one WebSocket that carries every message: `hello` (manifest and token) then `welcome`,
intents (acknowledged), observations and text both ways. The capabilities for text and audio follow
from what was given too: `text_display` declares `text.display`, `text_input` declares `text.input`,
a `source` `audio.capture` and a `sink` `audio.playback`, a `vad` `audio.speech_activity`, an `updater`
`device.update`, a `camera` `video.capture`, `on_media` `media.indicator`, `tools` or a `sink` `device.tools` (a
speaker offers the built-in `volume` tool, see `nestor_satellite.volume`), and a `sink` or `expression.emotion`
`device.acknowledge` (a short sound or a gesture for what `intent.acknowledge` means). Audio
travels over WebRTC (`nestor_satellite.webrtc`, the `voice` extra), offered once the link is welcomed with audio
allowed by a core that talks (`welcome.voice`). The microphone goes out only while the device is awake, from the
household's wake word heard by its `wake` engines or `wake()` to the core's `intent.sleep` (`nestor_satellite.wake`);
otherwise silence. The word is the one the core gives (`nestor_satellite.wake_word`). Sessions a person opens to watch
or call through the device, and still pictures, are in `media`; updates of the device's software in `update`; the
device's own tools in `tools`. What occupies the device (`engaged`) is told to the body.
"""

import asyncio
import contextlib
import functools
import importlib.util
import json
import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import websockets

from nestor_satellite import wire
from nestor_satellite.audio import AudioSink, AudioSource, Playback
from nestor_satellite.backoff import Backoff
from nestor_satellite.body import Body
from nestor_satellite.camera import Camera, read_qr
from nestor_satellite.codes import Enrollment, InvalidEnrollment
from nestor_satellite.dispatch import Dispatcher, TextDisplay
from nestor_satellite.engaged import Engagement, Use
from nestor_satellite.i18n import Messages
from nestor_satellite.media import Indicator, MediaSessions, VoiceHold
from nestor_satellite.pairing import (
    PAIRING_CODE,
    PAIRING_URI,
    Display,
    EnrollmentOutcome,
    Pairing,
    PairingFailed,
    TokenStore,
    Voice,
)
from nestor_satellite.protocol import (
    ACKNOWLEDGE,
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    EXPRESSION,
    MEDIA_INDICATOR,
    PERSON_DETECTION,
    SPEECH_ACTIVITY,
    TEXT_DISPLAY,
    TEXT_INPUT,
    TOOLS,
    UPDATE,
    VIDEO_CAPTURE,
    Attention,
    Capability,
    Manifest,
    Meaning,
    PairingMethod,
    ProtocolError,
)
from nestor_satellite.tools import ToolCalls, Tools
from nestor_satellite.update import Updater, Updates
from nestor_satellite.volume import Volume
from nestor_satellite.wake import DETECTION_RATE, VoiceActivity, WakeEngines, WakeGate, WakeSpec, Waking, cache_dir
from nestor_satellite.wake_word import WakeWords

if TYPE_CHECKING:
    from nestor_satellite.resampling import Resampler
    from nestor_satellite.speech import RecordedVoice
    from nestor_satellite.video import CameraFeed
    from nestor_satellite.webrtc import WebRtcAudio, WebRtcMedia

logger = logging.getLogger(__name__)

PING_S = 20.0  # the core pings this often; so does the satellite
SILENCE_S = 60.0  # nothing heard for this long: the link is lost (L4)
WELCOME_S = 15.0  # the core answers `hello` well within this (it closes a late one at 10 s)
AUDIO = frozenset({AUDIO_CAPTURE, AUDIO_PLAYBACK})
# Declared from what is given, never by hand.
WIRED = frozenset(
    {TEXT_INPUT, TEXT_DISPLAY, AUDIO_CAPTURE, AUDIO_PLAYBACK, SPEECH_ACTIVITY, UPDATE, VIDEO_CAPTURE, MEDIA_INDICATOR,
     TOOLS, ACKNOWLEDGE}
)  # fmt: skip


class Close(IntEnum):
    """Why the core closed the link (L2, L4, L5)."""

    STOPPING = 1001  # the core stops: reconnect
    OFF_CONTRACT = 4400  # `hello` late, off-contract or for another device: reconnect
    TOKEN_REFUSED = 4401  # forget the token and pair again
    REPLACED = 4409  # a newer link of this device took over: stop


class CapabilityNotAllowed(ProtocolError):
    """A message the device did not declare, or the household did not allow."""


class Satellite:
    def __init__(
        self,
        core: str | None,
        manifest: Manifest,
        *,
        tokens: TokenStore,
        body: Body | None = None,
        text_display: TextDisplay | None = None,
        text_input: bool = False,
        source: AudioSource | None = None,
        sink: AudioSink | None = None,
        cues: Iterable[Meaning] = tuple(Meaning),
        wake: WakeEngines | None = None,
        wake_word: WakeSpec | None = None,
        vad: VoiceActivity | None = None,
        display: Display | None = None,
        voice: Voice | None = None,
        camera: Camera | None = None,
        on_media: Indicator | None = None,
        updater: Updater | None = None,
        tools: Tools | None = None,
        enrolls_by: Iterable[PairingMethod] = (),
        enrollment: str | None = None,
        locale: str | None = None,
        environ: Mapping[str, str] | None = None,
        cache: str | Path | None = None,
        poll_s: float = 1.0,
        backoff_s: tuple[float, float] = (0.5, 30.0),
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """
        `core`: the core's base URL; `None` takes it from the pairing URI.
        `manifest`: the device and the capabilities of its body and sensors; text and audio follow from:
        `text_display(text, final)`: shows the assistant's words (`text.display`);
        `text_input`: a person can type on the device, sent with `send_text` (`text.input`);
        `source`, `sink`: the microphone and the speaker (`audio.capture`, `audio.playback`), over WebRTC:
        they need `pip install nestor-satellite[voice]`. Every WebRTC connection reaches the core through the ICE
        servers the core gives (R1), never servers of the device's own.
        `cues`: what the `sink` plays a short sound for when the core acknowledges a turn (`intent.acknowledge`): all
        meanings by default; leave `Meaning.HEARD` out for a device that stays silent while the assistant works.
        The microphone goes to the core only while the device is awake: from the household's wake word heard on the
        device, or from `wake()` (a button, a touch), until the core puts it to sleep or `cancel()`.
        `wake`, `vad`: what listens on the device, with a `source` (`WakeEngines(Keywords())` and `SileroVad()` of
        `nestor_satellite.detectors`, `pip install nestor-satellite[wake]`). `wake` builds what listens for the word,
        variants and sensitivity the core gives (W7); before it gives them, the device's own `wake_word`. `vad` also
        reports when people speak while it sleeps (`audio.speech_activity`) and lets the stream catch up after the
        word: without it, what was heard since the word stays as latency.
        `wake()` and `cancel()` are called on the event loop: from a button's thread, through
        `loop.call_soon_threadsafe`.
        `display`, `voice`: where a device code is presented (`device_code.display`, `device_code.speech`).
        Without either, a `sink` says it with the SDK's recorded voice.
        `camera`: films in the sessions a person opens and for still pictures (`video.capture`, needs
        `pip install nestor-satellite[video]`); QR codes of pairing URIs are read from it while pairing
        (`enrollment.qr`, the `qr` extra). With a `source` and a `sink`, people can also call through the device.
        `on_media(active)`: shows when something is filmed or heard in a session, or a picture taken (a light, a
        screen), returns at once (`media.indicator`).
        `updater`: how the software in `manifest.software` is updated when a person asks (`device.update`).
        `tools`: what the assistant can ask the device to do, listed in the manifest (`device.tools`); with a `sink`,
        the SDK adds its own `volume` tool (an application tool of that name is refused).
        `enrolls_by`: `PairingMethod.INPUT` when the driver can take a code typed on the device (`enroll`).
        `enrollment`: a pairing URI or an enrollment code from the device's configuration; by default
        `NESTOR_PAIRING_URI`, else `NESTOR_PAIRING_CODE`, from `environ` (the process environment).
        `locale`: the language people are addressed in; by default the environment's, else English.
        `cache`: where downloads are kept (the household's wake word model); by default `~/.cache/nestor-satellite`.
        `transport`: how HTTP reaches the core (httpx's default, unless a test or a custom TLS setup needs another).
        """
        if declared := sorted(manifest.names & WIRED):
            raise ValueError(
                f"{', '.join(declared)} follow from what the satellite is given (text_display, text_input, "
                "source, sink, vad, updater, camera, on_media, tools; a sink or expression.emotion): "
                "do not declare them"
            )
        if source is None and (wake is not None or vad is not None):
            raise ValueError("a wake word or a voice activity detector listens to a source: give the microphone")
        if wake_word is not None and wake is None:
            raise ValueError("a wake word is heard by engines: give them (wake)")
        env = os.environ if environ is None else environ
        self.messages = Messages(locale, env)
        provisioned = self._provisioned(enrollment, env)
        core = core or (provisioned.core if provisioned else None)
        if not core:
            raise ValueError(self.messages("no-core"))
        self.core, self.tokens = core.rstrip("/"), tokens
        audio = source is not None or sink is not None
        self._audio: WebRtcAudio | None = _webrtc() if audio else None
        self._media: WebRtcMedia | None = None
        self._feed: CameraFeed | None = None
        if camera is not None:
            self._feed = _feed(camera)
        if camera is not None or (source is not None and sink is not None):
            self._media = _webrtc_media()
        device = manifest.device.id
        self.volume: Volume | None = None
        """The device's volume, 0 to 100, with a `sink`: the assistant's `volume` tool and the application (`level`,
        `set`, e.g. from buttons) change the same level, kept across restarts."""
        self._sink: Playback | None = None  # one way in for everything it plays
        self._cues = frozenset(cues)
        offered = tools or Tools()
        if sink is not None:
            keep = functools.partial(tokens.keep_volume, self.core, device)
            self.volume = Volume(tokens.volume(self.core, device), keep, self.messages)
            self._sink = Playback(sink, self.volume)
            offered = offered.with_built_in(self.volume.tool())
        self._recorded: RecordedVoice | None = (
            _recorded_voice(self._sink, self.messages) if self._sink is not None else None
        )
        speech = self._recorded if display is None and voice is None else None
        wired = [
            name
            for name, given in ((TEXT_INPUT, text_input), (TEXT_DISPLAY, text_display is not None),
                                (AUDIO_CAPTURE, source is not None), (AUDIO_PLAYBACK, sink is not None),
                                (SPEECH_ACTIVITY, vad is not None),
                                (UPDATE, updater is not None), (VIDEO_CAPTURE, camera is not None),
                                (MEDIA_INDICATOR, on_media is not None), (TOOLS, bool(offered)),
                                (ACKNOWLEDGE, sink is not None or EXPRESSION in manifest.names))
            if given
        ]  # fmt: skip
        self.manifest = replace(
            manifest,
            capabilities=(*(Capability(name) for name in wired), *manifest.capabilities),
            pairing_methods=_methods(display, voice or speech, camera, enrolls_by),
            tools=offered.specs,
        )
        self.body = body or Body()
        self._engagement = Engagement(self._engaged)
        self._attention = Attention.GLANCE  # as the body was last told it, awake to the conversation
        self._tools = offered
        self._text_display = text_display
        self._gate = (
            WakeGate(source, word=None, vad=vad, send=self._offer, changed=self._voice,
                     messages=self.messages, unreachable=self._unreachable,
                     resample=_resampler() if wake is not None or vad is not None else None)
            if source is not None
            else None
        )  # fmt: skip
        self._words = (
            WakeWords(self._gate, wake, models=Path(cache or cache_dir()) / "wake-models", messages=self.messages)
            if self._gate is not None
            else None
        )
        self._own_word = wake_word
        self._camera = camera
        self._on_media = on_media
        self.updates = (
            Updates(updater, manifest.software.version, tokens.path.with_name(f"{tokens.path.stem}.update.json"))
            if updater is not None
            else None
        )
        self._pairing = Pairing(
            self.manifest,
            messages=self.messages,
            display=display,
            voice=voice,
            speech=speech,
            enrollment=provisioned.code if provisioned else None,
            refused=tokens.refused(self.core, device),
            on_refused=lambda code, reason: tokens.refuse(self.core, device, code, reason),
            on_identify=self.body.identify,
            poll_s=poll_s,
        )
        self._transport = transport
        self._backoff = backoff_s
        self._outbox: asyncio.Queue[dict[str, Any]] | None = None
        self.welcome: wire.Welcome | None = None
        self._ice: tuple[wire.IceServer, ...] = ()  # the core's last (R1): each new WebRTC connection takes them
        self._heard: tuple[wire.IceServer, ...] | None = None  # those of the voice's connection, while it is up
        self._renew: Callable[[], None] = lambda: None  # the voice made again with the latest servers, once at rest

    async def run(self) -> None:
        """Run until cancelled, or until a newer link of this device replaces this one: pair when
        needed, hold the link, and reconnect with a growing delay."""
        if self._sink is not None:
            await self._sink.start()
        backoff = Backoff(self._backoff)
        watching = asyncio.create_task(self.updates.watch()) if self.updates is not None else None
        hearing = asyncio.create_task(self._gate.run(self._backoff)) if self._gate is not None else None
        if self._words is not None and self._own_word is not None:
            self._words.local(self._own_word)
        try:
            async with httpx.AsyncClient(base_url=self.core, timeout=10, transport=self._transport) as http:
                while True:
                    failure, closed, welcomed = None, None, False
                    try:
                        token = await self._token(http)
                        closed, welcomed = await self._link_once(http, token)
                    except PairingFailed:
                        raise  # waiting will not fix it: a person must update the device or the core
                    except Exception as error:  # the network, the core restarting: try again later
                        failure = str(error) or type(error).__name__
                    if closed is Close.TOKEN_REFUSED:
                        logger.warning("%s", self.messages("token-refused"))
                        self.tokens.forget()
                        continue
                    if closed is Close.REPLACED:
                        logger.warning("%s", self.messages("link-replaced"))
                        return
                    if welcomed:
                        backoff.reset()
                    delay = backoff.next()
                    seconds = round(delay, 2)
                    if failure is not None:
                        logger.warning("%s", self.messages("link-failed", error=failure, seconds=seconds))
                    elif closed is Close.OFF_CONTRACT:
                        logger.warning("%s", self.messages("link-off-contract", seconds=seconds))
                    else:
                        logger.info("%s", self.messages("link-closed", seconds=seconds))
                    await asyncio.sleep(delay)
        finally:
            if watching is not None:
                watching.cancel()
            if self._words is not None:
                await self._words.close()
            if hearing is not None:
                hearing.cancel()
                await asyncio.gather(hearing, return_exceptions=True)  # the microphone closed
            if self._sink is not None:
                await self._sink.close()

    async def enroll(self, code_or_uri: str, *, method: PairingMethod = PairingMethod.INPUT) -> EnrollmentOutcome:
        """Hand in an enrollment code (or a pairing URI) typed on the device, at any time (QR codes
        read by the camera come here too). It is sent by the pairing in progress, or the next one;
        the outcome once the core answered."""
        if not method.enrollment or method not in self.manifest.pairing_methods:
            raise ValueError(f"{method} is not among this satellite's enrollment methods")
        try:
            code = Enrollment.read(code_or_uri).code
        except InvalidEnrollment:
            logger.warning("%s", self.messages("enrollment-invalid"))
            return EnrollmentOutcome.INVALID
        if not self._pairing.active and self.tokens.load(self.core, self.manifest.device.id):
            logger.info("%s", self.messages("enrollment-not-pending"))
            return EnrollmentOutcome.NOT_PENDING
        return await self._pairing.enroll(code, method)

    def send_text(self, text: str) -> bool:
        """Send what a person typed, a turn of the room's conversation; `False` when not connected
        (nothing is queued)."""
        return self._send(TEXT_INPUT, wire.text_input(text))

    def person_detected(self, count: int, confidence: float) -> bool:
        """Report people seen now; `False` when not connected (observations are not queued)."""
        return self._send(PERSON_DETECTION, wire.person_detected(count, confidence))

    @property
    def hears_words(self) -> bool:
        """Whether it listens for the household's word on the device (it was given `wake` engines)."""
        return self._words is not None and self._words.engines is not None

    @property
    def engaged(self) -> frozenset[Use]:
        """What occupies the device now, as the body was last told."""
        return self._engagement.uses

    def wake(self) -> bool:
        """A person woke the device (a button, a touch, its program): its microphone goes to the core at once, until
        the core puts it to sleep or `cancel`. `False` when it cannot: no link or audio to the core, or a call has the
        microphone."""
        return self._microphone().wake()

    def cancel(self) -> bool:
        """A person cut the device off while awake: back to sleep, the core told. `False` when it was not awake."""
        return self._microphone().cancel()

    def _voice(self, state: Waking) -> None:
        """Every wake starts at a glance, told to the body before the voice engages it."""
        if state is Waking.AWAKE:
            self._attention = Attention.GLANCE
            self.body.attention(Attention.GLANCE)
            self._engagement.begin(Use.VOICE)
        else:
            self._engagement.end(Use.VOICE)

    def _attend(self, attention: Attention) -> None:
        """`intent.attention`: told to the body when it changes while awake; asleep, it no longer applies."""
        if Use.VOICE in self._engagement.uses and attention is not self._attention:
            self._attention = attention
            self.body.attention(attention)

    def _engaged(self, uses: frozenset[Use]) -> None:
        """What occupies the device changed: the body shows it, and at rest the voice may take the latest servers."""
        self.body.engaged(uses)
        if not uses:
            self._renew()

    def cue(self, pcm: bytes, rate: int) -> None:
        """Play a short sound of the device's own (`pcm`, 16-bit mono at `rate`), as the acknowledgements' sounds play:
        between two frames of the core's voice, cutting the cue before it, at the device's volume, only on a speaker
        the household allowed (nothing before the core's welcome), never over what the recorded voice says or a call.
        Call it from the satellite's event loop (a `Body` method); returns at once."""
        if self._sink is None or self.welcome is None or not self._allows(AUDIO_PLAYBACK):
            return  # before the welcome, nothing says the household allowed it
        if (self._recorded is not None and self._recorded.speaking) or Use.CALL in self._engagement.uses:
            return
        self._sink.cue(_resampled(pcm, rate, self._sink.sample_rate))

    def _cue(self, meaning: Meaning) -> None:
        """`intent.acknowledge`'s sound for `meaning`, one of `cues`."""
        if self._sink is not None and meaning in self._cues:
            self.cue(_sound(meaning, self._sink.sample_rate), self._sink.sample_rate)

    def _microphone(self) -> WakeGate:
        if self._gate is None:
            raise CapabilityNotAllowed("waking needs a microphone (source)")
        return self._gate

    def _send(self, capability: str, message: dict[str, Any]) -> bool:
        if not self._allows(capability):
            raise CapabilityNotAllowed(f"{message['type']} needs the {capability} capability, declared and allowed")
        return self._offer(capability, message)

    def _offer(self, capability: str, message: dict[str, Any]) -> bool:
        """Queue a message the SDK sends of itself: `False` when not connected or not allowed."""
        if self._outbox is None or not self._allows(capability):
            return False
        self._outbox.put_nowait(message)
        return True

    def _allows(self, capability: str) -> bool:
        allowed = self.welcome.capabilities if self.welcome else self.manifest.names
        return capability in self.manifest.names and capability in allowed

    async def _token(self, http: httpx.AsyncClient) -> str:
        device = self.manifest.device.id
        if token := self.tokens.load(self.core, device):
            return token
        scanning = asyncio.ensure_future(self._scan()) if self._camera is not None else None
        try:
            token = await self._pairing.pair(http)
        finally:
            if scanning is not None:
                scanning.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await scanning
        self.tokens.save(self.core, device, token)
        return token

    async def _scan(self, interval_s: float = 0.2) -> None:
        """While pairing: the camera on, each new QR code handed in as an enrollment (`enrollment.qr`)."""
        assert self._camera is not None
        seen: set[str] = set()
        sent: set[asyncio.Task[EnrollmentOutcome]] = set()
        try:
            await self._camera.start()
        except Exception as error:
            logger.warning("%s", self.messages("camera-failed", error=str(error) or type(error).__name__))
            return
        try:
            while True:
                for text in read_qr(await self._camera.read()):
                    if text not in seen:
                        seen.add(text)
                        task = asyncio.ensure_future(self.enroll(text, method=PairingMethod.QR))
                        sent.add(task)
                        task.add_done_callback(sent.discard)
                await asyncio.sleep(interval_s)
        except EOFError as error:
            logger.warning("%s", self.messages("camera-failed", error=str(error)))
        finally:
            await self._camera.close()

    async def _link_once(self, http: httpx.AsyncClient, token: str) -> tuple[int | None, bool]:
        """One link, until the core closes it or it is lost: how it was closed, and whether it was welcomed."""
        url = "ws" + self.core.removeprefix("http") + f"/satellites/{self.manifest.device.id}/link"
        outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        updates = self.updates
        sessions: MediaSessions | None = None

        def media(intent_id: str, intent: wire.MediaIntent) -> None:
            if sessions is not None:
                sessions.handle(intent_id, intent)

        def wake_word(setting: wire.WakeSetting) -> None:
            """The household's word (W7), for a device that captures audio."""
            if self._words is not None and self._allows(AUDIO_CAPTURE):
                self._words.given(setting, http, f"/satellites/{self.manifest.device.id}/wake-model", token,
                                  lambda message: self._offer(AUDIO_CAPTURE, message))  # fmt: skip

        def ice(servers: tuple[wire.IceServer, ...]) -> None:
            """The core's servers (`welcome.ice`, then each `intent.ice`): for the next connections; those established
            keep theirs (R1), but the voice's, made again with them once the device is at rest."""
            self._ice = servers
            renew()

        def renew() -> None:
            """R1: the voice's connection, made with older servers, is made again with the latest while nothing
            occupies the device (asleep, no call, session or tool); never during a conversation."""
            if self._heard not in (None, self._ice) and not self._engagement.uses:
                self._heard = None
                voice.renew()

        calls = (
            ToolCalls(self._tools, outbox.put_nowait, engagement=self._engagement, messages=self.messages)
            if self._tools
            else None
        )

        def tool(call: wire.ToolCallIntent) -> None:
            """Every call is answered: by its tool, or with why none runs."""
            if calls is not None and self._allows(TOOLS):
                calls.handle(call)
            else:
                outbox.put_nowait(wire.tool_result(call.call_id, error="this device's tools are not allowed"))

        dispatcher = Dispatcher(self.body, outbox.put_nowait, text_display=self._text_display,
                                update=updates.request if updates is not None else None, media=media,
                                wake=self._gate.handle if self._gate is not None else None,
                                wake_word=wake_word, ice=ice, tool=tool, cue=self._cue,
                                attention=self._attend)  # fmt: skip
        tasks: list[asyncio.Task[Any]] = []
        refused = asyncio.Event()  # the core refused the token on the audio side
        voice = VoiceHold(None)
        welcomed = False
        self._renew = renew
        async with websockets.connect(
            url, open_timeout=10, ping_interval=PING_S, ping_timeout=SILENCE_S - PING_S
        ) as link:
            await link.send(json.dumps(wire.hello(self.manifest, token)))
            try:
                async with asyncio.timeout(WELCOME_S) as waiting:
                    async for raw in link:
                        if (welcome := dispatcher.handle(raw)) is None or welcomed:
                            continue
                        waiting.reschedule(None)
                        welcomed, self.welcome, self._outbox = True, welcome, outbox
                        ice(welcome.ice)
                        if self._gate is not None:
                            self._gate.linked()
                        if welcome.wake is not None:
                            wake_word(welcome.wake)
                        if (
                            self._feed is not None
                            and url.startswith("ws:")
                            and VIDEO_CAPTURE not in welcome.capabilities
                        ):
                            logger.warning("%s", self.messages("link-insecure"))  # M7: the device does not film
                        tasks.append(asyncio.create_task(_write(link, outbox)))
                        if updates is not None and (
                            reporting := updates.linked(welcome.capabilities, outbox.put_nowait)
                        ):
                            tasks.append(reporting)
                        if self._audio is not None and welcome.voice and welcome.capabilities & AUDIO:
                            hear = functools.partial(self._hear, http, token, welcome.capabilities, link, refused)
                            voice = VoiceHold(hear)
                            voice.start()
                        sessions = self._sessions(http, token, welcome.capabilities, outbox, voice)
                        self.body.connected(True)
            except websockets.ConnectionClosed:
                pass
            finally:
                self._outbox = None
                self._renew = lambda: None
                await voice.end()
                if sessions is not None:
                    await sessions.close()
                if calls is not None:
                    await calls.close()
                if updates is not None:
                    updates.unlinked()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if welcomed:
                    self.body.connected(False)
        return (Close.TOKEN_REFUSED if refused.is_set() else _close(link.close_code)), welcomed

    def _sessions(
        self, http: httpx.AsyncClient, token: str, allowed: frozenset[str], outbox: asyncio.Queue[Any], voice: VoiceHold
    ) -> MediaSessions | None:
        """The media sessions of a link welcomed with `allowed`, when the device films or can be called."""
        media, feed = self._media, self._feed
        if media is None:
            return None
        device = self.manifest.device.id

        async def connect(intent: wire.MediaOpenIntent) -> None:
            video = await feed.open() if intent.video and feed is not None else None
            try:
                await media.connect(http, device, token, intent.session, ice=self._ice, video=video,
                                    source=self._gate.tap() if intent.audio and self._gate is not None else None,
                                    sink=self._sink if intent.audio else None)  # fmt: skip
            finally:
                if video is not None and feed is not None:
                    await feed.release(video)

        return MediaSessions(
            allowed,
            films=feed is not None,
            calls=self._gate is not None and self._sink is not None,
            connect=connect,
            still=feed.still if feed is not None else None,
            reply=outbox.put_nowait,
            voice=voice,
            engagement=self._engagement,
            messages=self.messages,
            on_media=self._on_media,
        )

    async def _hear(
        self, http: httpx.AsyncClient, token: str, allowed: frozenset[str], link: Any, refused: asyncio.Event
    ) -> None:
        """While the link is up: the audio connection, offered again with a growing delay when it fails."""
        from nestor_satellite.webrtc import TokenRefused

        assert self._audio is not None
        backoff = Backoff(self._backoff)
        while True:
            failure = None
            self._heard = self._ice
            try:
                await self._audio.connect(
                    http,
                    self.manifest.device.id,
                    token,
                    ice=self._heard,
                    source=self._gate if AUDIO_CAPTURE in allowed else None,
                    sink=self._sink if AUDIO_PLAYBACK in allowed else None,
                    on_played=self._played,
                )
                backoff.reset()
            except TokenRefused:
                refused.set()
                await link.close()
                return
            except Exception as error:
                failure = str(error) or type(error).__name__
            finally:
                self._heard = None
            delay = backoff.next()
            if failure is not None:
                logger.warning("%s", self.messages("audio-failed", error=failure, seconds=round(delay, 2)))
            await asyncio.sleep(delay)

    def _unreachable(self) -> None:
        """Woken with no audio to the core: linked to a core that does not take this microphone, it only logs it;
        otherwise Nestor cannot be reached, and the device says so with its recorded voice, unless it is speaking."""
        if (
            self._outbox is not None
            and self.welcome is not None
            and not (self.welcome.voice and AUDIO_CAPTURE in self.welcome.capabilities)
        ):
            logger.warning("%s", self.messages("wake-not-allowed"))
            return
        logger.warning("%s", self.messages("core-unreachable"))
        if self._recorded is not None and not self._recorded.speaking:
            self._recorded.say("core-unreachable-spoken")

    def _played(self, pcm: bytes) -> None:
        self.body.heartbeat()
        if self._gate is not None:
            self._gate.played(pcm)

    def _provisioned(self, enrollment: str | None, env: Mapping[str, str]) -> Enrollment | None:
        source, text = next(
            ((name, value) for name, value in (("enrollment", enrollment), (PAIRING_URI, env.get(PAIRING_URI)),
                                               (PAIRING_CODE, env.get(PAIRING_CODE))) if value),
            (None, None),
        )  # fmt: skip
        if text is None:
            return None
        try:
            return Enrollment.read(text)
        except InvalidEnrollment:
            raise InvalidEnrollment(self.messages("enrollment-misconfigured", source=source)) from None


async def _write(link: Any, outbox: asyncio.Queue[dict[str, Any]]) -> None:
    """Send what was queued, in order, until the link closes."""
    with contextlib.suppress(websockets.ConnectionClosed):
        while True:
            await link.send(json.dumps(await outbox.get()))


def _close(code: int | None) -> int | None:
    try:
        return Close(code)
    except ValueError:
        return code


def _webrtc() -> "WebRtcAudio":
    try:
        from nestor_satellite.webrtc import WebRtcAudio
    except ImportError as error:
        raise RuntimeError("a microphone or a speaker needs `pip install nestor-satellite[voice]`") from error
    return WebRtcAudio()


def _webrtc_media() -> "WebRtcMedia":
    from nestor_satellite.webrtc import WebRtcMedia  # importable: the camera or the audio needed it already

    return WebRtcMedia()


def _resampler() -> "Resampler":
    from nestor_satellite.resampling import Resampler  # PyAV is there: a microphone needs the voice extra

    return Resampler(DETECTION_RATE)


def _recorded_voice(sink: AudioSink, messages: Messages) -> "RecordedVoice":
    from nestor_satellite.speech import RecordedVoice  # the voice extra is there: audio needs it

    return RecordedVoice(sink, messages)


def _sound(name: str, rate: int) -> bytes:
    from nestor_satellite.speech import sound  # the voice extra is there: a speaker needs it

    return sound(name, rate)


def _resampled(pcm: bytes, sample_rate: int, rate: int) -> bytes:
    from nestor_satellite.resampling import resample  # the voice extra is there: a speaker needs it

    return resample(pcm, sample_rate, rate)


def _feed(camera: Camera) -> "CameraFeed":
    try:
        from nestor_satellite.video import CameraFeed
    except ImportError as error:
        raise RuntimeError("a camera needs `pip install nestor-satellite[video]`") from error
    return CameraFeed(camera)


def _methods(
    display: Display | None, voice: object | None, camera: Camera | None, enrolls_by: Iterable[PairingMethod]
) -> tuple[PairingMethod, ...]:
    """What a person can pair this device with: provisioning always, and what its outputs and inputs allow.
    A QR code is declared only with a camera and the `qr` extra to read it: the SDK reads it, a driver cannot claim
    it, and a camera that only films pairs another way."""
    inputs = set(enrolls_by)
    if not inputs <= {PairingMethod.INPUT}:
        raise ValueError("enrolls_by takes PairingMethod.INPUT only: the others follow from the outputs and the camera")
    offered = inputs | {PairingMethod.PROVISIONING}
    offered |= {PairingMethod.DISPLAY} if display is not None else set()
    offered |= {PairingMethod.SPEECH} if voice is not None else set()
    offered |= {PairingMethod.QR} if camera is not None and importlib.util.find_spec("zxingcpp") else set()
    return tuple(m for m in PairingMethod if m in offered)
