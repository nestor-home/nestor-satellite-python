import argparse
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import av
import pytest

from nestor_satellite import (
    ACKNOWLEDGE,
    AUDIO_CAPTURE,
    AUDIO_PLAYBACK,
    PAIRING_CODE,
    PAIRING_URI,
    SPEECH_ACTIVITY,
    TEXT_DISPLAY,
    TEXT_INPUT,
    TOOLS,
    CapabilityNotAllowed,
    Device,
    Manifest,
    Meaning,
    PairingFailed,
    PairingMethod,
    Satellite,
    SilenceSource,
    TokenStore,
    Use,
    WakeSpec,
    cli,
    pypi,
    wire,
)
from nestor_satellite.i18n import Messages


def without_the_wake_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)
    monkeypatch.delitem(sys.modules, "nestor_satellite.detectors", raising=False)


@pytest.fixture(autouse=True)
def no_sound_card_and_no_pairing_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace())
    monkeypatch.delenv(PAIRING_URI, raising=False)
    monkeypatch.delenv(PAIRING_CODE, raising=False)


def test_the_command_runs_a_microphone_and_speaker_satellite_in_its_room(tmp_path: Path) -> None:
    args = cli.parse(
        [
            "run",
            "--core",
            "http://nestor.local:8471/",
            "--room",
            "cuisine",
            "--id",
            "pi-cuisine",
            "--token-file",
            str(tmp_path / "t.json"),
            "--input-device",
            "2",
            "--output-device",
            "USB",
        ]
    )
    satellite = cli.build(args)  # fmt: skip
    assert satellite.core == "http://nestor.local:8471"
    assert satellite.manifest.device.room == "cuisine"
    heard = {AUDIO_CAPTURE, AUDIO_PLAYBACK, SPEECH_ACTIVITY, ACKNOWLEDGE, TOOLS}
    assert satellite.manifest.names == heard, "the wake extra: people heard"
    assert satellite.hears_words, "the household's word, once Nestor gives it"
    assert satellite.tokens.path == tmp_path / "t.json"
    assert satellite.manifest.pairing_methods == (PairingMethod.SPEECH, PairingMethod.PROVISIONING), "it says its code"


@pytest.mark.parametrize(("platform", "format"), [("darwin", "avfoundation"), ("linux", "v4l2")])
async def test_a_camera_reads_qr_codes_through_the_platforms_video_input(
    monkeypatch: pytest.MonkeyPatch, platform: str, format: str
) -> None:
    monkeypatch.setattr(cli.sys, "platform", platform)
    satellite = cli.build(cli.parse(["run", "--core", "http://n:8471", "--room", "salon", "--camera", "0"]))
    assert PairingMethod.QR in satellite.manifest.pairing_methods
    opened: list[str | None] = []
    monkeypatch.setattr(av, "open", lambda _device, format, options: opened.append(format) or SimpleNamespace(
        decode=lambda video: iter(())))  # fmt: skip
    await cli._camera("0").start()
    assert opened == [format]


def test_a_headless_satellite_pairs_with_the_uri_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    uri = "nestor+http://nestor.local:8471/?code=K7QF2M9X"
    flagged = cli.build(cli.parse(["run", "--room", "salon", "--pairing-uri", uri, "--lang", "fr"]))
    assert (flagged.core, flagged.messages.language) == ("http://nestor.local:8471", "fr")
    monkeypatch.setenv(PAIRING_URI, uri.replace("nestor.local", "nestor.lan"))
    assert cli.build(cli.parse(["run", "--room", "salon"])).core == "http://nestor.lan:8471"


def test_a_code_alone_needs_the_cores_address(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit, match="NESTOR_PAIRING_URI"):
        cli.main(["run", "--room", "salon", "--pairing-code", "K7QF-2M9X", "--lang", "en"])
    with pytest.raises(SystemExit):
        cli.parse(["run", "--room", "salon", "--pairing-code", "K7QF2M9X", "--pairing-uri", "nestor+http://n/?code=x"])
    assert "not allowed with argument" in capsys.readouterr().err


def test_the_device_id_defaults_to_a_slug_of_the_host_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "Raspberry Pi.local")
    assert cli.default_id() == "raspberry-pi"
    monkeypatch.setattr(cli.socket, "gethostname", lambda: "...")
    assert cli.default_id() == "satellite"


def test_main_runs_the_satellite_until_interrupted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ran: list[Any] = []

    async def run(self: Satellite) -> None:
        ran.append(self.manifest.device.id)
        raise KeyboardInterrupt

    monkeypatch.setattr(Satellite, "run", run)
    cli.main(["run", "--core", "http://h:8471", "--room", "salon", "--id", "pi", "--token-file", str(tmp_path / "t")])
    assert ran == ["pi"]


def test_a_satellite_that_cannot_be_paired_exits_with_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def run(self: Satellite) -> None:
        raise PairingFailed("update the device")

    monkeypatch.setattr(Satellite, "run", run)
    with pytest.raises(SystemExit) as exited:
        cli.main(["run", "--core", "http://h:8471", "--room", "salon", "--token-file", str(tmp_path / "t")])
    assert exited.value.code == 1


@pytest.mark.parametrize(
    ("flags", "names"),
    [(["--text"], {AUDIO_CAPTURE, AUDIO_PLAYBACK, SPEECH_ACTIVITY, TEXT_INPUT, TEXT_DISPLAY, ACKNOWLEDGE, TOOLS}),
     (["--text", "--no-voice"], {TEXT_INPUT, TEXT_DISPLAY}),
     (["--no-voice"], set())],
    ids=["voice and text", "text only", "neither"],
)  # fmt: skip
def test_the_command_runs_in_writing_aloud_or_both(tmp_path: Path, flags: list[str], names: set[str]) -> None:
    args = cli.parse(
        ["run", "--core", "http://n:8471", "--room", "bureau", "--token-file", str(tmp_path / "t"), *flags]
    )
    assert cli.build(args).manifest.names == names


class Lines:
    """Standard input: the lines a person typed, then the end."""

    def __init__(self, *lines: str) -> None:
        self.lines = [f"{line}\n" for line in lines]

    def __iter__(self) -> Any:
        return iter(self.lines)


async def test_lines_typed_on_stdin_are_sent_and_answers_printed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    typed = ["Bonjour", "  ", "x" * 5000, "hors ligne", "refusé", "Merci"]
    monkeypatch.setattr(cli.sys, "stdin", Lines(*typed))
    args = cli.parse(["run", "--core", "http://n:8471", "--room", "bureau", "--token-file", str(tmp_path / "t"),
                      "--text", "--no-voice"])  # fmt: skip
    sent: list[str] = []

    def send_text(self: Satellite, text: str) -> bool:
        wire.text_input(text)  # too long: refused before it is sent
        if text == "refusé":
            raise CapabilityNotAllowed("the household did not allow typing")
        sent.append(text)
        return text != "hors ligne"

    async def run(self: Satellite) -> None:
        while sent[-1:] != ["Merci"]:
            await asyncio.sleep(0.01)

    monkeypatch.setattr(Satellite, "send_text", send_text)
    monkeypatch.setattr(Satellite, "run", run)
    await cli.serve(cli.build(args), typing=True)
    assert sent == ["Bonjour", "hors ligne", "Merci"], "blank lines skipped"
    for said in ("Too long to send: 4,000 characters at most.", "the text was not sent", "did not allow typing"):
        assert said in caplog.text
    cli._print("Il est midi.", True)
    assert capsys.readouterr().out == "Il est midi.\n"


def test_a_managed_command_can_be_updated_from_nestor(tmp_path: Path) -> None:
    common = ["run", "--core", "http://nestor.local:8471", "--room", "salon", "--token-file", str(tmp_path / "t.json")]
    managed = cli.build(cli.parse([*common, "--text", "--no-voice", "--managed"]))
    assert "device.update" in managed.manifest.names
    assert managed.manifest.to_json()["software"]["name"] == "nestor-satellite"
    assert "device.update" not in cli.build(cli.parse([*common, "--text", "--no-voice"])).manifest.names


@pytest.mark.parametrize(
    ("flags", "wake", "extras"),
    [
        (["--text", "--no-voice"], True, ""),
        ([], False, "[sounddevice,voice]"),
        ([], True, "[sounddevice,voice,wake]"),
    ],
    ids=["in writing", "aloud", "aloud with a wake word"],
)
async def test_an_update_from_nestor_keeps_what_the_command_runs_with(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str], wake: bool, extras: str
) -> None:
    if not wake:
        without_the_wake_extra(monkeypatch)
    installed: list[str] = []

    async def pip(command: list[str], timeout_s: float) -> bool:
        installed.append(command[-1])
        return True

    monkeypatch.setattr(pypi, "_run", pip)
    monkeypatch.setattr(pypi.shutil, "which", lambda _: None)
    common = ["run", "--core", "http://n:8471", "--room", "salon", "--token-file", str(tmp_path / "t"), "--managed"]
    updates = cli.build(cli.parse([*common, *flags])).updates
    assert updates is not None
    await updates.updater.install("99.0.0")
    assert installed[0] == f"nestor-satellite{extras}==99.0.0"


def test_the_wake_options_go_together_and_with_the_voice(tmp_path: Path) -> None:
    common = ["run", "--core", "http://n:8471", "--room", "salon", "--token-file", str(tmp_path / "t")]
    (tmp_path / "kws").mkdir()
    own = cli.build(cli.parse([*common, "--wake-word", "Richie", "--keywords-model", str(tmp_path / "kws")]))
    assert own.hears_words
    for flags, error in (
        (["--no-voice", "--text", "--enter-to-talk"], "need the voice"),
        (["--no-voice", "--text", "--wake-word", "Richie"], "need the voice"),
        (["--no-voice", "--text", "--wake-sensitivity", "0.7"], "need the voice"),
        (["--keywords-model", str(tmp_path / "missing")], "no folder"),
        (["--wake-variants", "Ritchie"], "go with --wake-word"),
        (["--wake-word", "Richie", "--wake-sensitivity", "1.5"], "sensitivity is from 0 to 1"),
    ):
        with pytest.raises(ValueError, match=error):
            cli.build(cli.parse([*common, *flags]))


def test_a_satellite_nothing_wakes_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run(self: Satellite) -> None:
        return None

    monkeypatch.setattr(Satellite, "run", run)
    common = ["run", "--core", "http://h:8471", "--room", "salon", "--lang", "en", "--token-file", str(tmp_path / "t")]
    cli.main(common)
    assert "only right after a question" not in caplog.text, "it hears the household's word"
    without_the_wake_extra(monkeypatch)
    cli.main(common)
    assert "only right after a question" in caplog.text
    caplog.clear()
    cli.main([*common, "--enter-to-talk"])
    assert "only right after a question" not in caplog.text


async def test_enter_wakes_the_satellite_and_cuts_it_off_typed_text_still_goes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli.sys, "stdin", Lines("", "Bonjour", "", "", "fin"))
    args = cli.parse(["run", "--core", "http://n:8471", "--room", "bureau", "--token-file", str(tmp_path / "t"),
                      "--text", "--enter-to-talk"])  # fmt: skip
    done: list[str] = []
    state = {"audio": False, "awake": False}  # the first wake finds no audio yet

    def wake(self: Satellite) -> bool:
        done.append("wake")
        state["awake"], state["audio"] = state["audio"], True
        return state["awake"]

    def cancel(self: Satellite) -> bool:
        done.append("cancel")
        was, state["awake"] = state["awake"], False
        return was

    def send_text(self: Satellite, text: str) -> bool:
        done.append(text)
        return True

    async def run(self: Satellite) -> None:
        while done[-1:] != ["fin"]:
            await asyncio.sleep(0.01)

    for name, method in (("wake", wake), ("cancel", cancel), ("send_text", send_text), ("run", run)):
        monkeypatch.setattr(Satellite, name, method)
    await cli.serve(cli.build(args), typing=True, talking=True)
    assert done == ["cancel", "wake", "Bonjour", "cancel", "wake", "cancel", "fin"]


def test_a_wake_word_without_the_wake_extra_says_which_extra_it_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    without_the_wake_extra(monkeypatch)
    for flags in (["--wake-word", "Richie"], ["--keywords-model", "kws"]):
        with pytest.raises(RuntimeError, match=r"nestor-satellite\[wake\]"):
            cli.build(cli.parse(["run", "--core", "http://n:8471", "--room", "salon", *flags]))
    plain = cli.build(cli.parse(["run", "--core", "http://n:8471", "--room", "salon"]))
    assert (plain.hears_words, plain.manifest.names) == (False, {AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, TOOLS})


def test_the_command_shows_when_it_listens(capsys: pytest.CaptureFixture[str]) -> None:
    shown = cli.Shown(Messages("fr"))
    for uses in ({Use.VOICE}, {Use.VOICE, Use.TOOL}, {Use.TOOL}, frozenset()):
        shown.engaged(frozenset(uses))
    assert capsys.readouterr().err.splitlines() == ["J'écoute.", "Endormi."], "when the voice wakes and sleeps only"


def test_a_driver_built_on_the_sdk_takes_its_audio_from_its_own_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def options(argv: list[str], wake_word: str | None) -> dict[str, Any]:
        parser = argparse.ArgumentParser(prog="my-robot")
        cli.add_audio_arguments(parser, wake_word=wake_word)
        return cli.audio_options(parser.parse_args(argv))

    def satellite(argv: list[str], wake_word: str | None) -> Satellite:
        robot = Manifest(Device("robot", "robot", "salon"))
        return Satellite("http://n:8471", robot, tokens=TokenStore(tmp_path / "t"), environ={},
                         **options(argv, wake_word))  # fmt: skip

    robot = satellite(["--input-device", "2"], wake_word="Reachy")
    heard = {AUDIO_CAPTURE, AUDIO_PLAYBACK, SPEECH_ACTIVITY, ACKNOWLEDGE, TOOLS}
    assert robot.manifest.names == heard, "a word heard, people heard"
    assert robot.hears_words
    own = options(["--wake-variants", "Ritchie, Richi,Ritchie", "--wake-sensitivity", "0.8"], wake_word="Richie")
    assert own["wake_word"] == WakeSpec("Richie", ("Ritchie", "Richi"), 0.8)
    assert options([], wake_word=None)["cues"] == list(Meaning), "every acknowledgement heard"
    assert options(["--no-heard-cue"], wake_word=None)["cues"] == [Meaning.DONE, Meaning.FAILED], "silent at work"
    without_the_wake_extra(monkeypatch)
    assert satellite([], wake_word=None).manifest.names == {AUDIO_CAPTURE, AUDIO_PLAYBACK, ACKNOWLEDGE, TOOLS}


async def test_a_driver_that_wraps_the_satellite_is_served_with_its_own_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli.sys, "stdin", Lines(""))
    satellite = Satellite("http://n:8471", Manifest(Device("robot", "robot", "salon")),
                          tokens=TokenStore(tmp_path / "t"), environ={}, source=SilenceSource())  # fmt: skip
    woken: list[bool] = []
    monkeypatch.setattr(Satellite, "wake", lambda self: woken.append(True) or True)

    async def run() -> None:  # the driver's own: its robot, then the satellite
        while not woken:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(cli.serve(satellite, talking=True, run=run()), 5)
    assert woken == [True]
