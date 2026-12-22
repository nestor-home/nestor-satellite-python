# nestor-satellite

Python SDK to write **satellites** for [Nestor](https://nestorhome.dev): devices (a Raspberry Pi
speaker, a robot, a screen with a keyboard) that pair with a Nestor server, hold one WebSocket link
to it, talk with the assistant in writing, aloud or both, carry out its intents and report what they
observe, following the `nestor.satellite/1` protocol. A device with a camera can be watched, and one
with a microphone and a speaker called, in sessions a person opens in Nestor. It does not depend on
the Nestor server; audio (WebRTC) is the `voice` extra and the camera the `video` extra: a device in
writing needs neither.

**Documentation:** [nestorhome.dev/docs/sdks/python](https://nestorhome.dev/docs/sdks/python/)
(pairing options, the command, conformance).

```bash
pip install 'nestor-satellite[voice,sounddevice,wake]'
NESTOR_PAIRING_URI='nestor+http://nestor.local:8471/?code=K7QF2M9X' nestor-satellite run --room salon

pip install nestor-satellite      # in writing only: type on stdin, read the answers
nestor-satellite run --core http://nestor.local:8471 --room bureau --text --no-voice
```

A driver of your own:

```python
import asyncio

from nestor_satellite import EXPRESSION, IDENTIFY, Body, Device, Manifest, Meaning, Satellite, TokenStore
from nestor_satellite.devices import Microphone, Speaker


class Led(Body):
    def behavior(self, behavior):
        print("attitude:", behavior)  # idle, listening, thinking, speaking

    def expression(self, expression, intensity):
        print("expression:", expression, intensity)

    def identify(self):
        print("blink!")  # a person is telling devices apart

    def engaged(self, uses):
        print("busy:", sorted(uses))  # voice, call, live, snapshot, tool: raise the head while not empty

    def attention(self, attention):
        print("attention:", attention)  # glance as it wakes: peek; conversation: head up, follow the person

    def acknowledge(self, meaning):
        # heard: at work on it; done: a quick action, nothing will be said; failed: no answer will come.
        # The SDK plays a short sound for it on the speaker; without one, a light shows it.
        print("acknowledged:", meaning)


satellite = Satellite(
    "http://nestor.local:8471",
    Manifest.of(Device("enceinte-salon", "raspberry-pi-4", "salon"), EXPRESSION, IDENTIFY),
    tokens=TokenStore("~/.config/nestor-satellite/enceinte-salon.json"),
    body=Led(),
    source=Microphone(),  # audio.capture, with the voice extra
    sink=Speaker(),  # audio.playback
    text_display=lambda text, final: print(text),  # text.display
    text_input=True,  # text.input: satellite.send_text("…")
)
asyncio.run(satellite.run())  # pairs the first time, then stays connected and reconnects
```

The text and audio capabilities follow from what the satellite is given; the manifest declares the
others (body, sensors).

The microphone goes to Nestor only while the device is awake; asleep, it sends silence. Something wakes it: the
household's word, heard on the device (`pip install 'nestor-satellite[wake]'`), or a person through its program (a
button, a touch). Nestor puts it back to sleep once the conversation ends, and may keep listening right after a question it
asked aloud. A device with no trigger never sends its microphone otherwise. Woken while Nestor cannot be reached, a
device with a speaker says so in its own recorded voice and goes back to sleep.

The household has one word, set in Nestor (by default the assistant's name) and given to every device that captures
audio, with its variants (other spellings that should wake it: "Ritchie" for "Richie") and a sensitivity from 0 to 1
(higher wakes more easily, and more often by mistake). The device listens for them and tells Nestor how.

Any word works at once by keyword spotting ([sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), Apache-2.0). This is
not speech recognition: nothing is transcribed. The word and each variant are spelled into the pieces the model knows
(accents dropped, upper-cased, split into words at punctuation other than an apostrophe, longest piece first), and
the model searches the sound for those sequences only. The sensitivity `s` sets, for every keyword, a boosting score `0.5 + s` and a trigger threshold `0.45 - 0.4 s`: at 0.5,
sherpa-onnx's defaults (1.0 and 0.25), and the same formula in every Nestor SDK. The default model,
`sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01` (Apache-2.0), is downloaded once from sherpa-onnx's releases,
checked by its size and SHA-256 and kept in `~/.cache/nestor-satellite`. It was trained on English: a name far from
English is heard less well, and variants help.

A model trained elsewhere for the household's word can be added in Nestor with its format. Engines are registered by
format: a device fetches the model only when it has an engine for that format, checks its size and SHA-256 and keeps it
by its digest. This SDK runs `livekit-v2` models, trained with
[livekit-wakeword](https://github.com/livekit/livekit-wakeword) 2 (Apache-2.0): it wakes when the model's score reaches
`0.9 - 0.8 s` (0.5 at the middle, where livekit-wakeword calibrates its models), and hears the word only, not its
variants. For another format, or when the model cannot be fetched, checked or loaded, the device spots the word by
keywords and tells Nestor why.

```python
from nestor_satellite import WakeEngines, WakeSpec
from nestor_satellite.detectors import ENGINES, Keywords, SileroVad

satellite = Satellite(
    ...,
    source=Microphone(),
    wake=WakeEngines(Keywords(), ENGINES),  # Keywords(folder): another sherpa-onnx model
    wake_word=WakeSpec("Richie", variants=("Ritchie",)),  # until Nestor gives its word
    vad=SileroVad(),  # audio.speech_activity, and the word counts only right after speech
    body=MyBody(),  # MyBody.engaged(uses): Use.VOICE while awake, to show it
)
button.on_press = lambda: loop.call_soon_threadsafe(satellite.wake)  # from its thread; satellite.cancel cuts it off
```

An engine is a function of a `WakeSpec` (word, variants, sensitivity and, for a model's engine, the checked file and
its format) that returns a `WakeWord`. With the extra installed, the command listens for the household's word;
`--wake-word Richie`, `--wake-variants Ritchie,Richi` and `--wake-sensitivity 0.6` apply until Nestor gives its word,
`--keywords-model folder` replaces the default keyword spotting model. `--enter-to-talk` wakes it by Enter: an empty
line wakes it, another cuts it off. Woken by its word, the device sends the word whole, then the rest: Nestor takes
the word off what it hears. With a `vad`, a word counts only if speech was heard in the second before it: a
noise, music or silence that a detector mistakes for the word does not wake the device. The extra brings sherpa-onnx and livekit-wakeword for the word and ONNX Runtime for Silero VAD (MIT),
whose 1.2 MB model ships in the SDK's wheel: a wheel cannot keep a file for an extra only. See
[Waking](https://nestorhome.dev/docs/satellites/protocol/) in the protocol.

A driver with a command of its own takes the same audio arguments from `nestor_satellite.cli`:

```python
from nestor_satellite import cli

cli.add_audio_arguments(parser)  # --wake-word, --wake-variants, --wake-sensitivity, --keywords-model, ...
satellite = Satellite(..., **cli.audio_options(args))  # source, sink, and with the wake extra wake, vad, wake_word
await cli.serve(satellite, talking=args.enter_to_talk, run=my_driver.run())  # stdin followed while it runs
```

A camera (`pip install 'nestor-satellite[video]'`) is filmed only in a session a person opens in
Nestor, and a microphone with a speaker also takes calls. The SDK keeps the rules itself: it connects
only when its link asks, for what it was allowed, ends the session when told, at its time limit or
when the link drops, steps the assistant's voice aside during a call, and never listens on a port.

```python
from nestor_satellite import PiCamera  # or OpenCvCamera(0), AvCamera(...), PatternCamera() to try

satellite = Satellite(
    "https://nestor.example.org",
    manifest,
    tokens=tokens,
    camera=PiCamera(size=(1280, 720)),  # video.capture, and QR codes while pairing (`qr` extra)
    source=Microphone(),  # a call needs both
    sink=Speaker(),
    on_media=led.set,  # media.indicator: on while something is filmed or heard
)
```

Nestor lets a device film only over TLS (`https://`), or on the core's machine. See
[Media sessions](https://nestorhome.dev/docs/satellites/protocol/) in the protocol.

Every WebRTC connection (the voice, a session) reaches Nestor through the STUN and TURN servers Nestor gives, with the
credentials it makes for the device, and through no other: a device has no ICE setting of its own. A connection keeps
the servers it started with; the next one takes the latest. The voice's connection is the exception: given new servers,
it is made again with them as soon as the device is asleep and nothing occupies it, never during a conversation. aiortc
uses only the first STUN server and the first TURN server it is given (a TURN over UDP or TCP, or TLS over TCP), and
reads no IPv6 address: it leaves such an address aside.

What occupies the device reaches the body as one set, each time it changes: `Body.engaged(uses)`, with `Use.VOICE`
while awake, `Use.CALL` and `Use.LIVE` during a call or while a person watches, `Use.SNAPSHOT` while a picture is
taken and `Use.TOOL` while one of its tools runs. A robot raises its head while the set is not empty and lowers it once
it is. Each wake starts at a glance: `Body.attention(Attention.GLANCE)` comes just before `Use.VOICE`, for a light,
quick sign (the device woke for one request). When Nestor answers a second turn in the same wake, it makes it a
conversation, once: `Body.attention(Attention.CONVERSATION)`, for full
attention (head up, following the person). Sleep ends it through `engaged`. A body that ignores it shows `Use.VOICE`
alone. Nestor also tells the device, without a word, what became of a turn: `Body.acknowledge(meaning)` is called with
`Meaning.HEARD` (the turn was heard and Nestor is at work on it; again when the answer is slow), `Meaning.DONE` (a quick
action was done, a light turned on, and nothing will be said) or `Meaning.FAILED` (Nestor could not answer: no words
will come). A speaker the household allowed plays a short sound for each (CC0, in `voice/`): a soft note, a rising
chime, two low notes going down; between two frames of Nestor's voice, a new one cutting the one before, never over a
call or what the device says by itself. `cues` picks the meanings heard on the speaker (`--no-heard-cue` on the command
line leaves out `HEARD`, for a device that stays silent while Nestor works); the body is told every one.
`satellite.cue(pcm, rate)` plays a short sound of the device's own (16-bit mono, brought to the speaker's rate) by the
same rules, at the device's volume. The SDK
declares `device.acknowledge` itself when the device can show it (a speaker, or `expression.emotion` declared), and
Nestor sends acknowledgements only to a device allowed it.

A device can offer tools to the assistant: Nestor gives them to the model in the conversations that go through the
device, as `device_<name>`, with the risk it declares.

```python
from nestor_satellite import Risk, Tools

tools = Tools()


DIRECTION = {"type": "object", "properties": {"direction": {"enum": ["left", "right"]}}, "required": ["direction"]}


@tools.tool("Turn the head toward a direction of the room.", risk=Risk.WRITE, parameters=DIRECTION)
async def look_toward(arguments):
    await robot.turn(arguments["direction"])
    return "done"  # what the model reads


satellite = Satellite(..., tools=tools)  # device.tools, and the tools in the manifest
```

The SDK checks each schema when the tool is declared and the arguments against it, answers every call once within
9 s (Nestor waits 10 s) and turns a failure into an error the model reads; a call the household did not allow is
answered with an error too. A handler is an `async def` and runs on the event loop: give slow work to a thread. One
still running at 9 s is cancelled, and the device stays busy (`Use.TOOL`) until it has stopped. At most 20 tools.

A device with a speaker also offers the built-in tool `volume` (risk `write`): the model turns the sound up or down by
15, or sets it from 0 to 100. It is a software gain on everything the device plays (Nestor's voice, calls, the
acknowledgements' sounds, the recorded voice), 0 is silence and 100, the default, leaves the sound unchanged. The level
is kept in the state file next to the token, so a restart keeps it. The application reads and changes the same level,
e.g. from buttons:

```python
satellite.volume.level  # 0 to 100
satellite.volume.set(satellite.volume.level + 10)  # clamped to 0..100 and kept
```

An application cannot declare a tool named `volume`, and it counts within the 20 tools.

Updates from Nestor: run the command with `--managed` (under a service manager), or give a driver
`updater=PypiUpdater("my-satellite", module="my_satellite")` and name its package in the manifest
(`software=Software.of("my-satellite")`). The device finds newer versions on PyPI itself, installs
one only when a person asks for it in Nestor, starts again on it, and goes back to the previous one
if it is not welcomed within a minute. See
[Updates](https://nestorhome.dev/docs/satellites/protocol/) in the protocol.

The recorded voice that says device codes is shared under CC BY 4.0, the acknowledgements' sounds under CC0: see
[`src/nestor_satellite/voice/LICENSE`](src/nestor_satellite/voice/LICENSE).

## Development

The tests run the SDK against the Nestor server's conformance suite: the server (`nestor-home`) is a
dev dependency, pinned and taken from PyPI. To test against a local checkout of the server instead
(the project's environment wins over `uv run --with`): `uv pip install -e '../nestor[voice]'`, then
`uv run --no-sync pytest`; `uv sync` puts the pinned server back.

```bash
uv sync --all-extras
uv run lefthook install      # pre-push: ruff, ty and the lock on the pushed files
uv run ruff check && uv run ruff format --check && uv run ty check && uv run pytest
```

## License

MIT
