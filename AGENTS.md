# AGENTS.md

`nestor-satellite` is the Python SDK for Nestor satellite drivers. This file is for coding agents:
read it before changing anything.

## Commands

```bash
uv sync --all-extras         # dev group included, with the server (nestor-home) from PyPI
uv run lefthook install      # pre-push: ruff, ty and the lock on the pushed files
uv run ruff check && uv run ruff format --check && uv run ty check && uv run pytest
```

All four must pass; CI runs them on Python 3.12 to 3.14. `pytest` measures branch coverage and fails
under 95 %. Manage dependencies with `uv add` / `uv remove` only, and commit `uv.lock`.

## Layout

```text
src/nestor_satellite/
├── protocol.py   values of nestor.satellite/1: Device, Capability, Manifest, PairingMethod, Behavior, Expression
├── wire.py       the JSON envelope: messages the satellite sends, parsing what the core sends
├── schemas/      JSON Schemas copied from the server (do not edit by hand)
├── codes.py      enrollment codes (Crockford base32) and pairing URIs (nestor+http://…/?code=…)
├── pairing.py    Pairing: device code or enrollment code, Display / Voice ports, TokenStore (token and
│                 refused code hashes, mode 600)
├── speech.py     RecordedVoice: the device code and a few sentences; a sound for each meaning of an acknowledgement
│                 (`sound`), from voice/ (`voice` extra)
├── camera.py     Camera port, Frame, AvCamera (PyAV), OpenCvCamera, PiCamera (Picamera2), PatternCamera,
│                 read_qr (ZXing-C++, the `qr` extra): enrollment.qr and video.capture
├── i18n.py       Messages: what people read and hear, from locales/<lang>/satellite.ftl (en, fr)
├── client.py     Satellite: pairing, the WebSocket link (hello/welcome, acks, observations, text, close
│                 codes, reconnection), audio offered once welcomed
├── dispatch.py   Dispatcher: each message from the core to the body or the text display, acknowledged
├── body.py       Body: what a driver overrides to carry out intents (identify and acknowledge included) and to show
│                 what occupies the device (engaged)
├── engaged.py    Use, Engagement: what occupies the device (voice, conversation, call, live, snapshot, tool), counted by the SDK
├── tools.py      Tools, Tool, ToolCalls: the device's own tools (device.tools), each call checked against its schema,
│                 timed out and answered once
├── volume.py     Volume: the device's volume, a gain on all it plays, the built-in `volume` tool, kept with the token
├── audio.py      AudioSource / AudioSink ports and doubles (no dependency)
├── webrtc.py     WebRtcAudio, WebRtcMedia, track adapters: voice and media sessions over WebRTC (aiortc), through the
│                 ICE servers the core gave last (R1; aiortc uses the first STUN and the first TURN only); the
│                 voice made again with new ones once the device is at rest (`Satellite`, `VoiceHold.renew`)
├── video.py      CameraFeed, CameraTrack, still pictures in JPEG (`video` extra)
├── media.py      MediaSessions: rules M1 to M3 of media sessions, the voice stepping aside during a call
├── wake.py       WakeGate: rules W1 to W6 of waking, between the microphone and the audio; WakeWord and VoiceActivity
│                 ports, WakeSpec, WakeEngines (keywords and an engine per model format), Waking (what the body shows)
├── wake_word.py  WakeWords: rule W7, the household's word, variants and sensitivity from the core; a model fetched
│                 only for a format with an engine, checked by size and SHA-256, kept by its digest
├── backoff.py    Backoff: the growing delay before trying again (link, audio connection, microphone)
├── resampling.py Resampler (PyAV): 16-bit mono PCM to another rate, one per stream; for the speaker, the clips
│                 and the detectors (the microphone resampled once for both)
├── detectors.py  Keywords and KeywordWakeWord (sherpa-onnx keyword spotting, `tuning` of the sensitivity shared with
│                 the other SDKs), SileroVad (Silero VAD on ONNX Runtime, model in silero/): the `wake` extra, one thread each
├── devices.py    Microphone / Speaker through PortAudio (optional `sounddevice` extra)
└── cli.py        nestor-satellite run; for drivers' own commands: add_audio_arguments, audio_options, serve, follow_stdin
scripts/          voice.py records voice/ (Kokoro) and makes its sounds, voice_bench.py measures it (Whisper)
tests/            behaviour tests, including the server's black-box conformance suite
```

## Rules

1. **Never import `nestor`** from `src/`: drivers stay independent of the server. The server is a
   dev dependency, used only by tests (its conformance suite and its wire codec).
2. **The server owns the protocol.** `src/nestor_satellite/schemas/` is a copy of
   the schemas of a `nestor-home` release. To refresh:
   `uvx --from nestor-home==<version> nestor satellites schemas --out src/nestor_satellite/schemas/`,
   then adapt `wire.py`/`protocol.py` until the tests pass. Every message the SDK sends is validated
   against these schemas in the tests.
3. **Be lenient in what you read, strict in what you send.** An unknown message type from a newer
   core is ignored; a malformed known one is logged and dropped; what the SDK sends is checked first.
4. **The network loop never waits for the device.** `Body` methods return at once; a driver animates
   in its own task. Physical safety (limits, watchdogs) lives in the driver and never depends on
   the link being up.
5. **Secrets:** the token is written with mode 600 and forgotten when the core refuses it.
6. **Pairing follows the standard** (https://nestorhome.dev/docs/satellites/protocol/, rules P1 to P8): an
   enrollment code is sent at once, a device code is presented on every output (always the log), a
   refused enrollment code is never sent again, `429` waits `Retry-After`. Pairing methods are
   derived from the outputs and inputs a driver gives, never declared by hand.
7. **The voice clips are owned here.** `voice/` is recorded by `uv run --with kokoro-onnx==0.6.1 python
   scripts/voice.py` from `device-code-spoken` and the sentences of `speech.SENTENCES`: change them, record
   again, measure with `scripts/voice_bench.py`, then copy `voice/` to the TypeScript and Rust SDKs. Only voices whose
   licence allows redistribution, written in `voice/LICENSE`. The sounds of `speech.SOUNDS` (one for each meaning of
   `intent.acknowledge`: `heard`, `done`, `failed`) are synthesised by the same script, under CC0; `--sounds` makes
   them again without recording the clips.
8. **Voice is an extra.** The base package (pairing, link, text, intents, observations) never imports
   aiortc or PyAV (tested): `webrtc.py`, `video.py` and `speech.py` are imported only when a source,
   a sink or a camera is given. Text, audio and video capabilities follow from what the satellite is
   given, never declared by hand.
9. **A method is declared only when the SDK carries it out**: `enrollment.qr` only with a `camera`
   the SDK reads QR codes from, `device_code.speech` only with a voice or a speaker.
10. **Every sentence for people goes through the catalogues** (`locales/en`, `locales/fr`, same
   messages and variables, short, no em-dash). The core's English `detail` is never shown, only logged.
11. **Media sessions keep M1 to M4 in the SDK** (`media.py`): a connection only for an
   `intent.media.open` of the link and what `welcome` allowed, an end at `close`, `max_s` and when the
   link drops, `on_media` before anything is sent, no listening port. A driver cannot bypass them.
12. **Waking keeps W1 to W7 in the SDK** (`wake.py`, `wake_word.py`): asleep, only silence goes out; awake from the
   word or `wake()` until `intent.sleep`, `cancel()` or the loss of the link or the audio; woken by the word, the word
   goes whole first (`detectors.span`: the engine's delay plus 0.13 s a letter of the longest spelling, the same
   in the three SDKs) and the core takes it off the text; `intent.listen` only right
   after the core's voice; the word is the household's, and a model is used only once its SHA-256 matches. There is no
   continuous microphone, and a driver cannot bypass the gate. With a voice activity, a word counts only within
   `WORD_AFTER_SPEECH_S` (1 s) after speech (this SDK's own rule). Engines of the `wake` extra have permissive licences
   only, their frontends and training data included. The sensitivity's mapping (`detectors.tuning`) is the same in
   the Rust and TypeScript SDKs: change it in all three.
13. **The body hears what occupies the device, never the raw states.** `Body.engaged(uses)` gets the whole set each
   time it changes; every part of the SDK that occupies the device (the voice, the conversation it turns into on
   `intent.attention`, media sessions, still pictures, tool calls) begins and ends its `Use` on the one `Engagement`,
   which holds `CONVERSATION` only with `VOICE` and ends both together. The names of `Use`, `Body.acknowledge(meaning)`,
   `Meaning`, `cues`, the tools API and their limits (20 tools, 9 s, 8000 characters of output, 500 of error), and that
   rule of `Engagement`, are the same in the TypeScript and Rust SDKs.
14. **A tool call is answered once**, whatever happens, its result or why it failed: a schema checked against the
   meta-schema when the tool is declared, arguments checked against it (a schema that cannot be checked is an error,
   not a crash), the handler timed out before the core gives up (10 s) and counted as `Use.TOOL` until it has really
   ended, an exception turned into its `error`, a call the household did not allow answered with an error. Calls end
   with the link. `jsonschema` is imported only once a tool is declared.
15. **One way into the speaker** (`audio.Playback`): the core's voice, calls, the recorded voice and the
   acknowledgements' sounds all write through it, one write at a time, at the device's volume. A cue plays between two
   frames, whole unless the next cue cuts it, and is skipped while the recorded voice speaks (its words are never cut)
   or a call is open. The same rule in the TypeScript and Rust SDKs.
16. **The volume is the SDK's.** A device with a speaker declares the built-in tool `volume` itself (an application
   tool of that name is refused); its name, description, schema, step (15), clamping (0 to 100), errors and output
   text, its linear gain (`sample * level / 100`) and its place in the state file (`"volume"`, written only when not
   100, kept when the token is forgotten) are the same in the TypeScript and Rust SDKs: change them in all three.

## Code conventions

- Python 3.12+ syntax, fully typed and checked with `ty`; `ruff`, line length 120. English only.
- Values are frozen dataclasses; closed sets are `StrEnum`s. Small classes, one concept per module.
- Async: explicit timeouts, cancellation honoured, resources released in `close`.
- Keep the repository lean: no new Markdown files.

## Tests

- Test behaviour, not implementation: one behaviour per test, named as a sentence.
- Tests run in random order (`pytest-randomly`, seed printed at the top): a test never relies on another. Replay
  an order with `pytest --randomly-seed=<seed>`.
- Hardware is replaced by doubles (`SilenceSource`, `RecordingSink`, a fake `sounddevice` module).
- Uncovered code is either tested for a real behaviour or deleted — never excluded.
