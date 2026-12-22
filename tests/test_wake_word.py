"""The household's wake word on the device (W7), through a satellite linked to a core: the word, variants and
sensitivity the core gives are what the engine is asked for, a model is fetched only for a format the device has an
engine for, checked and kept by its digest, and the device says truthfully what it listens with. The engines are
doubles that say what they were asked to build; the real ones are in `test_detectors`."""

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest

from nestor_satellite import (
    AUDIO_PLAYBACK,
    Detection,
    RecordingSink,
    Satellite,
    VoiceActivity,
    WakeEngines,
    WakeSpec,
    WakeWord,
)

from .core import Core, Link
from .room import Hum
from .test_client import linked, running, satellite

MODEL = b"a model trained for Richie"
DIGEST = hashlib.sha256(MODEL).hexdigest()
FORMAT = "acme-v1"  # a format the doubles have an engine for


class Said(WakeWord):
    """Hears what the room says (`room`), word by word: its word or a variant wakes it."""

    def __init__(self, spec: WakeSpec, room: list[str]) -> None:
        self.word, self._heard, self._room = spec.word, {spec.word, *spec.variants}, room

    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        if self._room and self._room.pop(0) in self._heard:
            return Detection(self.word, 0.9)
        return None


class Engines:
    """Builds `Said` words by keywords and, for `FORMAT`, by model; refuses the words in `unspellable` and, with
    `broken_models`, every model. `built` is what each engine was asked for."""

    def __init__(self, *, unspellable: tuple[str, ...] = (), broken_models: bool = False) -> None:
        self.built: list[tuple[str, WakeSpec]] = []
        self.room: list[str] = []  # what people say, word by word
        self._unspellable, self._broken = unspellable, broken_models
        self.registry = WakeEngines(self.keywords, {FORMAT: self.model})

    def keywords(self, spec: WakeSpec) -> WakeWord:
        if spec.word in self._unspellable:
            raise ValueError(f"the keyword spotting model cannot spell {spec.word!r}")
        self.built.append(("keywords", spec))
        return Said(spec, self.room)

    def model(self, spec: WakeSpec) -> WakeWord:
        self.built.append(("model", spec))
        if self._broken:
            raise ValueError(f"this device cannot load {FORMAT} models")
        return Said(spec, self.room)

    def asked(self) -> list[tuple[str, str]]:
        return [(engine, spec.word) for engine, spec in self.built]


class Speaking(VoiceActivity):
    """People speak in the room: the word is heard right after speech."""

    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        return True


def device(core: Core, tmp_path: Path, uri: str, engines: Engines | None, **options: Any) -> Satellite:
    return linked(core, tmp_path, uri, source=Hum(), sink=RecordingSink(), wake=engines.registry if engines else None,
                  vad=Speaking() if engines else None, cache=tmp_path / "cache", **options)  # fmt: skip


def setting(word: str, model: bytes | None = None, *, digest: str | None = None, model_format: str = FORMAT,
            variants: tuple[str, ...] = (), sensitivity: float = 0.5) -> dict[str, Any]:  # fmt: skip
    sent: dict[str, Any] = {"word": word, "variants": list(variants), "sensitivity": sensitivity}
    if model is not None:  # absent without a model
        sent["model"] = {"format": model_format, "sha256": digest or hashlib.sha256(model).hexdigest(),
                         "size": len(model)}  # fmt: skip
    return sent


async def said(core: Core, link: Link, engines: Engines, word: str) -> dict[str, Any]:
    """The room says `word` once the audio is up: what the device sent for it."""
    assert core.voice is not None
    await (await core.voice.next()).frames("audio", 1)  # the audio flows: a wake reaches the core
    engines.room.append(word)
    return (await link.next_of("observation.wake"))["payload"]


async def test_the_households_word_variants_and_sensitivity_from_the_welcome_reach_the_engine(tmp_path: Path) -> None:
    engines = Engines()
    given = setting("Richie", variants=("Ritchie", "Richi"), sensitivity=0.8)
    async with Core(voice=True, wake=given).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            report = await link.next_of("observation.wake_word")
            assert report["payload"] == {"word": "Richie", "engine": "keywords"}
            woke = await said(core, link, engines, "Ritchie")
    assert woke == {"by": "word", "word": "Richie", "score": 0.9}, "a variant wakes it, as the household's word"
    assert engines.built == [("keywords", WakeSpec("Richie", ("Ritchie", "Richi"), 0.8))]


async def test_a_new_word_from_the_core_replaces_the_old_one_at_once(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie")).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            await link.next_of("observation.wake_word")
            await link.send_raw("intent.wake_word", setting("Nestor", sensitivity=0.2), id="word-1")
            assert (await link.next_of("ack"))["payload"] == {"of": "word-1"}
            report = await link.next_of("observation.wake_word")
            assert report["payload"] == {"word": "Nestor", "engine": "keywords"}
            engines.room.append("Richie")  # the old word: nobody listens for it any more
            assert await said(core, link, engines, "Nestor") == {"by": "word", "word": "Nestor", "score": 0.9}
    assert engines.built == [("keywords", WakeSpec("Richie")), ("keywords", WakeSpec("Nestor", sensitivity=0.2))]


async def test_only_a_new_sensitivity_builds_the_word_again(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie")).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            await link.next_of("observation.wake_word")
            await link.send_raw("intent.wake_word", setting("Richie", sensitivity=0.9), id="word-1")
            await link.next_of("observation.wake_word")
    assert [spec.sensitivity for _, spec in engines.built] == [0.5, 0.9]


async def test_a_model_of_a_known_format_is_fetched_with_the_token_checked_and_kept_by_its_digest(
    tmp_path: Path,
) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie", MODEL)).serving() as core:
        core.models[DIGEST] = MODEL
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            report = await link.next_of("observation.wake_word")
            assert report["payload"] == {"word": "Richie", "engine": "model"}
            await link.send_raw("intent.wake_word", setting("Richie"), id="word-1")
            assert (await link.next_of("observation.wake_word"))["payload"]["engine"] == "keywords"
            await link.send_raw("intent.wake_word", setting("Richie", MODEL), id="word-2")
            assert (await link.next_of("observation.wake_word"))["payload"]["engine"] == "model"
    assert core.fetched == [DIGEST], "the second time, from the disk"
    assert engines.asked() == [("model", "Richie"), ("keywords", "Richie"), ("model", "Richie")]
    _, with_model = engines.built[0]
    assert with_model.model is not None and with_model.model.format == FORMAT
    assert with_model.model.path.read_bytes() == MODEL
    assert (tmp_path / "cache" / "wake-models" / DIGEST).read_bytes() == MODEL


async def test_a_model_of_a_format_it_has_no_engine_for_is_never_fetched_and_keywords_listen(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie", MODEL, model_format="livekit-v2")).serving() as core:
        core.models[DIGEST] = MODEL
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            report = (await link.next_of("observation.wake_word"))["payload"]
            assert await said(core, link, engines, "Richie") == {"by": "word", "word": "Richie", "score": 0.9}
    assert report == {
        "word": "Richie",
        "engine": "keywords",
        "error": "this device has no engine for livekit-v2 models",
    }
    assert core.fetched == []
    assert engines.asked() == [("keywords", "Richie")]


@pytest.mark.parametrize(
    ("served", "given", "why"),
    [(MODEL.upper(), setting("Richie", MODEL), "does not match its SHA-256"),
     (MODEL, setting("Richie", MODEL, digest="0" * 64), "does not match its SHA-256"),
     (None, setting("Richie", MODEL), "404"),
     (MODEL + b" and more", setting("Richie", MODEL), "larger than"),
     (MODEL, setting("Richie", MODEL), f"cannot load {FORMAT} models")],
    ids=["a file that is not the model", "a digest the file does not have", "no such model on the core",
         "a larger file", "a model it cannot load"],
)  # fmt: skip
async def test_a_model_that_cannot_be_used_leaves_the_word_to_keywords_and_says_why(
    tmp_path: Path, served: bytes | None, given: dict[str, Any], why: str
) -> None:
    engines = Engines(broken_models="cannot load" in why)
    async with Core(voice=True, wake=given).serving() as core:
        if served is not None:
            core.models[given["model"]["sha256"]] = served
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            report = (await link.next_of("observation.wake_word"))["payload"]
            assert (report["word"], report["engine"]) == ("Richie", "keywords")
            assert why in report["error"]
            assert await said(core, link, engines, "Richie") == {"by": "word", "word": "Richie", "score": 0.9}
    kept = tmp_path / "cache" / "wake-models"
    assert [p.name for p in kept.iterdir()] == ([DIGEST] if "cannot load" in why else []), "never kept unchecked"


async def test_a_word_it_cannot_listen_for_is_said_so(tmp_path: Path) -> None:
    async with Core(voice=True, wake=setting("東京")).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, Engines(unspellable=("東京",)))):
            report = (await (await core.next_link()).next_of("observation.wake_word"))["payload"]
    assert (report["engine"], "cannot spell" in report["error"]) == ("none", True)


@pytest.mark.parametrize(
    ("model", "error"),
    [(None, {}), (MODEL, {"error": f"this device has no engine for {FORMAT} models"})],
    ids=["no model", "a model it cannot read"],
)
async def test_without_engines_it_says_it_listens_for_no_word_and_names_a_model_it_cannot_read(
    tmp_path: Path, model: bytes | None, error: dict[str, str]
) -> None:
    async with Core(voice=True, wake=setting("Richie", model)).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, None)):
            report = (await (await core.next_link()).next_of("observation.wake_word"))["payload"]
    assert report == {"word": "Richie", "engine": "none", **error}
    assert core.fetched == [], "nothing to load a model into"


async def test_a_link_opened_again_is_told_the_same_without_building_it_again(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie")).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            first = (await link.next_of("observation.wake_word"))["payload"]
            await link.close(1001)
            again = (await (await core.next_link()).next_of("observation.wake_word"))["payload"]
    assert first == again == {"word": "Richie", "engine": "keywords"}
    assert engines.asked() == [("keywords", "Richie")]


async def test_its_own_word_holds_until_the_core_gives_one(tmp_path: Path) -> None:
    engines = Engines()
    own = WakeSpec("Jarvis", ("Djarvis",), 0.7)
    async with Core(voice=True).serving() as core:  # a core that gives no word
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines, wake_word=own)):
            link = await core.next_link()
            assert await said(core, link, engines, "Djarvis") == {"by": "word", "word": "Jarvis", "score": 0.9}
            await link.send_raw("intent.wake_word", setting("Richie"), id="word-1")
            assert (await link.next_of("observation.wake_word"))["payload"]["word"] == "Richie"
    assert engines.built == [("keywords", own), ("keywords", WakeSpec("Richie"))]


async def test_a_device_not_allowed_to_capture_audio_is_given_no_word(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie")).serving() as core:
        uri = await core.enrollment([AUDIO_PLAYBACK])
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            await link.send_raw("intent.wake_word", setting("Nestor"), id="word-1")
            assert (await link.next_of("ack"))["payload"] == {"of": "word-1"}
            await asyncio.sleep(0.2)
            assert link.received.empty(), "no observation.wake_word"
    assert engines.built == []


def test_a_wake_word_needs_engines_and_a_microphone(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="engines"):
        satellite(tmp_path, source=Hum(), wake_word=WakeSpec("Richie"))
    with pytest.raises(ValueError, match="give the microphone"):
        satellite(tmp_path, wake=Engines().registry)


@pytest.mark.parametrize(
    "spec",
    [{"word": ""}, {"word": "x" * 65}, {"word": "Richie", "variants": ("Ritchie", "Ritchie")},
     {"word": "Richie", "variants": tuple(f"R{i}" for i in range(11))}, {"word": "Richie", "sensitivity": 1.5}],
    ids=["no word", "a word too long", "a variant twice", "too many variants", "a sensitivity above 1"],
)  # fmt: skip
def test_a_word_off_the_protocols_limits_is_refused_before_it_is_listened_for(spec: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="wake word"):
        WakeSpec(**spec)
