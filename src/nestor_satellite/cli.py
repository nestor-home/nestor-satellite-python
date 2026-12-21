"""`nestor-satellite run`: this machine as a satellite of a Nestor core, by voice, in writing or both.

    nestor-satellite run --core http://nestor.local:8471 --room salon
    nestor-satellite run --pairing-uri "nestor+http://nestor.local:8471/?code=K7QF2M9X" --room salon
    nestor-satellite run --core http://nestor.local:8471 --room bureau --text --no-voice
    nestor-satellite run --core http://nestor.local:8471 --room salon --wake-word Richie --wake-variants Ritchie,Richi
    nestor-satellite run --core http://nestor.local:8471 --room bureau --enter-to-talk

By default its microphone and speaker (`pip install 'nestor-satellite[voice,sounddevice]'`): useful on
a Raspberry Pi with a USB speakerphone. Its microphone goes to Nestor only once woken: by the household's word, which
Nestor gives, heard on the device (`pip install 'nestor-satellite[wake]'`; `--wake-word` until Nestor gives one), or by
Enter with `--enter-to-talk` (an empty line wakes it, another cuts it off); with neither, only right after a question
Nestor asks aloud. With `--text`, each line typed
on its standard input is sent to Nestor and the answers are printed; `--no-voice` leaves the microphone and speaker
out. Give it the pairing URI of an enrollment code made in Nestor (flag, or `NESTOR_PAIRING_URI`), or type in
Nestor the pairing code it says on its speaker (and logs); with `--camera`, show it the QR code of a
pairing URI. With `--camera` (`pip install 'nestor-satellite[video,qr]'`), the people allowed to can
also watch through it from Nestor, and with the microphone and speaker call through it. The token is
then kept in `~/.config/nestor-satellite/<id>.json`. With `--managed`, a person can update it from
Nestor: it installs the newer version from PyPI into the environment it runs from, then starts again
with the same command (run it under a service manager all the same).
"""

import argparse
import asyncio
import contextlib
import logging
import re
import socket
import sys
import threading
from collections.abc import Awaitable, Sequence
from pathlib import Path
from typing import Any

from nestor_satellite.body import Body
from nestor_satellite.client import CapabilityNotAllowed, Satellite
from nestor_satellite.codes import InvalidEnrollment
from nestor_satellite.engaged import Use
from nestor_satellite.i18n import Messages
from nestor_satellite.pairing import PairingFailed, TokenStore
from nestor_satellite.protocol import Device, Manifest, Meaning, ProtocolError
from nestor_satellite.wake import WakeEngines, WakeSpec
from nestor_satellite.wire import TYPED_MAX

logger = logging.getLogger("nestor_satellite")


def default_id() -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", socket.gethostname().lower().split(".")[0]).strip("-")
    return (slug or "satellite")[:64]


def parse(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="nestor-satellite", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run a satellite: microphone and speaker, typed text, or both")
    run.add_argument(
        "--core", help="the core's voice server, e.g. http://nestor.local:8471 (default: the pairing URI's)"
    )
    enrollment = run.add_mutually_exclusive_group()
    enrollment.add_argument("--pairing-uri", help="pair with this enrollment code's URI (default: $NESTOR_PAIRING_URI)")
    enrollment.add_argument("--pairing-code", help="pair with this enrollment code (default: $NESTOR_PAIRING_CODE)")
    run.add_argument("--lang", help="the language of what it says, en or fr (default: the environment's)")
    run.add_argument("--room", required=True, help="the room the satellite is in (a slug: salon, cuisine…)")
    run.add_argument("--id", default=default_id(), help="this device's id (default: the host name)")
    run.add_argument("--model", default="python-satellite")
    run.add_argument("--token-file", help="where the token is kept (default: ~/.config/nestor-satellite/<id>.json)")
    run.add_argument("--text", action="store_true", help="send the lines typed on stdin, print the answers")
    run.add_argument(
        "--voice", action=argparse.BooleanOptionalAction, default=True, help="use the microphone and speaker"
    )
    add_audio_arguments(run)
    run.add_argument(
        "--camera",
        help="film with this camera when a person opens a session, and read QR codes of pairing URIs from it "
        "(FFmpeg device: 0 on macOS, /dev/video0 on Linux)",
    )
    run.add_argument(
        "--managed", action="store_true", help="a person can update it from Nestor (from PyPI, into this environment)"
    )
    run.add_argument("-v", "--verbose", action="store_true")
    return parser.parse_args(argv)


def add_audio_arguments(parser: argparse.ArgumentParser, *, wake_word: str | None = None) -> None:
    """The arguments of a satellite's microphone and speaker, for any command built on the SDK: `--wake-word` (by
    default `wake_word`), `--wake-variants`, `--wake-sensitivity`, `--keywords-model`, `--enter-to-talk`,
    `--no-heard-cue`, `--input-device`, `--output-device`. `audio_options` reads them."""
    default = f"{wake_word!r} by default" if wake_word else "none by default"
    parser.add_argument(
        "--wake-word",
        default=wake_word,
        help=f'wake on this word until Nestor gives the household\'s, e.g. "hey nestor" ({default}; the wake extra)',
    )
    parser.add_argument(
        "--wake-variants",
        help='other spellings of that word, separated by commas, e.g. "Ritchie,Richi"',
    )
    parser.add_argument(
        "--wake-sensitivity",
        type=float,
        help="how easily that word wakes it, from 0 to 1: higher wakes more easily, and more often by mistake "
        "(default: 0.5)",
    )
    parser.add_argument(
        "--keywords-model",
        help="the folder of a sherpa-onnx keyword spotting model, to spot any word (default: an English one, "
        "downloaded once)",
    )
    parser.add_argument(
        "--enter-to-talk", action="store_true", help="an empty line on stdin wakes it, another cuts it off"
    )
    parser.add_argument(
        "--no-heard-cue",
        action="store_true",
        help="play no sound when Nestor heard a request and works on it (the sounds of done and failed stay)",
    )
    parser.add_argument("--input-device", help="PortAudio input device, name or index (default: the system's)")
    parser.add_argument("--output-device", help="PortAudio output device, name or index (default: the system's)")


def audio_options(args: argparse.Namespace) -> dict[str, Any]:
    """The keyword arguments of `Satellite` for the arguments of `add_audio_arguments`: `source` and `sink` (the
    `sounddevice` extra), and with the `wake` extra installed `wake`, `vad` and the device's own `wake_word`: the
    device then listens for the household's word. Raises `ValueError` for a missing folder or a word off its limits,
    `RuntimeError` for a missing extra."""
    own = _own_word(args)
    from nestor_satellite.devices import Microphone, Speaker

    cues = [m for m in Meaning if not (args.no_heard_cue and m is Meaning.HEARD)]
    options: dict[str, Any] = {"source": Microphone(device=_device(args.input_device)),
                               "sink": Speaker(device=_device(args.output_device)), "cues": cues}  # fmt: skip
    try:
        from nestor_satellite.detectors import ENGINES, Keywords, SileroVad
    except ImportError as error:
        if own is not None or args.keywords_model:
            raise RuntimeError("a wake word needs `pip install nestor-satellite[wake]`") from error
        return options
    keywords = Path(args.keywords_model) if args.keywords_model else None
    if keywords is not None and not keywords.is_dir():
        raise ValueError(f"--keywords-model: no folder {keywords}")
    return options | {"wake": WakeEngines(Keywords(keywords), ENGINES), "vad": SileroVad(), "wake_word": own}


def _own_word(args: argparse.Namespace) -> WakeSpec | None:
    """The device's own word from `--wake-word`, `--wake-variants` and `--wake-sensitivity`."""
    if not args.wake_word:
        if args.wake_variants or args.wake_sensitivity is not None:
            raise ValueError("--wake-variants and --wake-sensitivity go with --wake-word")
        return None
    variants = tuple(dict.fromkeys(v.strip() for v in (args.wake_variants or "").split(",") if v.strip()))
    sensitivity = 0.5 if args.wake_sensitivity is None else args.wake_sensitivity
    return WakeSpec(args.wake_word, variants, sensitivity)


def build(args: argparse.Namespace) -> Satellite:
    options: dict[str, Any] = {}
    waking = (args.wake_word, args.wake_variants, args.wake_sensitivity is not None, args.keywords_model,
              args.enter_to_talk)  # fmt: skip
    if not args.voice and any(waking):
        raise ValueError("waking opens the microphone: the --wake-* options, --keywords-model and --enter-to-talk "
                         "need the voice")  # fmt: skip
    if args.voice:
        options |= audio_options(args)
    if args.text:
        options |= {"text_input": True, "text_display": _print}
    if args.managed:
        from nestor_satellite.pypi import PypiUpdater

        extras = []
        if args.voice:
            extras += ["voice", "sounddevice"]
        if "wake" in options:
            extras.append("wake")
        package = f"nestor-satellite[{','.join(extras)}]" if extras else "nestor-satellite"
        options["updater"] = PypiUpdater(package, module="nestor_satellite")
    tokens = TokenStore(args.token_file or f"~/.config/nestor-satellite/{args.id}.json")
    return Satellite(
        args.core,
        Manifest(Device(args.id, args.model, args.room)),
        tokens=tokens,
        enrollment=args.pairing_uri or args.pairing_code,
        locale=args.lang,
        camera=_camera(args.camera),
        body=Shown(Messages(args.lang)),
        **options,
    )


class Shown(Body):
    """In a terminal: says when the microphone wakes or sleeps."""

    def __init__(self, messages: Messages) -> None:
        self._messages = messages
        self._listening = False

    def engaged(self, uses: frozenset[Use]) -> None:
        if (Use.VOICE in uses) != self._listening:
            self._listening = Use.VOICE in uses
            state = "awake" if self._listening else "asleep"
            print(self._messages("waking", state=state), file=sys.stderr, flush=True)


def _print(text: str, final: bool) -> None:
    print(text, flush=True)


async def serve(
    satellite: Satellite, *, typing: bool = False, talking: bool = False, run: Awaitable[None] | None = None
) -> None:
    """Run the satellite, following stdin (`follow_stdin`) when `typing` or `talking`, until it ends. `run`: what runs
    it when a driver wraps it (`satellite.run()` by default)."""
    running = satellite.run() if run is None else run
    if not typing and not talking:
        return await running
    reading = asyncio.create_task(follow_stdin(satellite, typing=typing, talking=talking))
    try:
        await running
    finally:
        reading.cancel()


async def follow_stdin(satellite: Satellite, *, typing: bool = False, talking: bool = False) -> None:
    """The lines typed on standard input, until it ends, for any satellite run from a terminal: with `typing`, each
    line is sent as typed text; with `talking`, an empty line (any line without `typing`) wakes the satellite, or cuts
    it off when awake. Read in a daemon thread: a blocked read never holds the process."""
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[str | None] = asyncio.Queue()

    def read() -> None:
        for line in sys.stdin:
            loop.call_soon_threadsafe(lines.put_nowait, line)
        loop.call_soon_threadsafe(lines.put_nowait, None)

    threading.Thread(target=read, name="stdin", daemon=True).start()
    while (line := await lines.get()) is not None:
        text = line.strip()
        if talking and not (typing and text):
            if not satellite.cancel():
                satellite.wake()  # refused: the satellite says why
        elif text:
            try:
                sent = satellite.send_text(text)
            except CapabilityNotAllowed:
                logger.warning("%s", satellite.messages("text-not-allowed"))
            except ProtocolError:
                logger.warning("%s", satellite.messages("text-too-long", max=TYPED_MAX))
            else:
                if not sent:
                    logger.warning("%s", satellite.messages("text-not-sent"))


def _camera(device: str | None) -> Any:
    if device is None:
        return None
    from nestor_satellite.camera import AvCamera

    if sys.platform == "darwin":  # AVFoundation delivers what the camera offers, at its own rate
        return AvCamera(device, format="avfoundation", options={"framerate": "30", "video_size": "1280x720"})
    return AvCamera(device, format="v4l2")


def _device(value: str | None) -> int | str | None:
    return int(value) if value is not None and value.isdigit() else value


def main(argv: Sequence[str] | None = None) -> None:
    args = parse(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(levelname)s %(message)s")
    try:
        satellite = build(args)
    except (InvalidEnrollment, ValueError, RuntimeError) as error:  # RuntimeError: a missing extra
        sys.exit(f"nestor-satellite: {error}")
    if args.voice and not satellite.hears_words and not args.enter_to_talk:
        logger.warning("%s", satellite.messages("no-trigger"))
    with contextlib.suppress(KeyboardInterrupt):
        try:
            asyncio.run(serve(satellite, typing=args.text, talking=args.enter_to_talk))
        except PairingFailed:
            sys.exit(1)  # already said why, in the log
