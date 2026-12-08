"""The household's wake word on the device (W7), through a satellite linked to a core: the word the core gives is the
one listened for, a model is fetched, checked and kept by its digest, and the device says truthfully what it listens
with. The engines are doubles that say what they were asked to build; the real ones are in `test_detectors`."""

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest

from nestor_satellite import AUDIO_PLAYBACK, Detection, RecordingSink, Satellite, WakeEngines, WakeWord

from .core import Core, Link
from .room import Hum
from .test_client import linked, running, satellite

MODEL = b"a livekit-wakeword model"
DIGEST = hashlib.sha256(MODEL).hexdigest()


class Said(WakeWord):
    """Hears what the room says (`room`), word by word: its own word wakes it."""

    def __init__(self, word: str, room: list[str]) -> None:
        self.word, self._room = word, room

    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        if self._room and self._room.pop(0) == self.word:
            return Detection(self.word, 0.9)
        return None


class Engines(WakeEngines):
    """Builds `Said` words; refuses the words in `unspellable` and, with `broken_models`, every model."""

    def __init__(self, *, unspellable: tuple[str, ...] = (), broken_models: bool = False) -> None:
        self.built: list[tuple[str, ...]] = []
        self.room: list[str] = []  # what people say, word by word
        self._unspellable, self._broken = unspellable, broken_models

    def keywords(self, word: str) -> WakeWord:
        if word in self._unspellable:
            raise ValueError(f"the keyword spotting model cannot spell {word!r}")
        self.built.append(("keywords", word))
        return Said(word, self.room)

    def model(self, word: str, path: Path) -> WakeWord:
        self.built.append(("model", word, path.read_bytes().decode()))
        if self._broken:
            raise ValueError(f"{path} is not a valid ONNX model")
        return Said(word, self.room)


def device(core: Core, tmp_path: Path, uri: str, engines: Engines | None, **options: Any) -> Satellite:
    return linked(core, tmp_path, uri, source=Hum(), sink=RecordingSink(), wake=engines, cache=tmp_path / "cache",
                  **options)  # fmt: skip


def setting(word: str, model: bytes | None = None, digest: str | None = None) -> dict[str, Any]:
    if model is None:
        return {"word": word, "model": None}
    return {"word": word, "model": {"sha256": digest or hashlib.sha256(model).hexdigest(), "size": len(model),
                                    "format": "livekit-wakeword"}}  # fmt: skip


async def said(core: Core, link: Link, engines: Engines, word: str) -> dict[str, Any]:
    """The room says `word` once the audio is up: what the device sent for it."""
    assert core.voice is not None
    await (await core.voice.next()).frames("audio", 1)  # the audio flows: a wake reaches the core
    engines.room.append(word)
    return (await link.next_of("observation.wake"))["payload"]


async def test_the_households_word_from_the_welcome_is_listened_for_and_said(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie")).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            report = await link.next_of("observation.wake_word")
            assert report["payload"] == {"word": "Richie", "engine": "keywords", "error": None}
            assert await said(core, link, engines, "Richie") == {"by": "word", "word": "Richie", "score": 0.9}


async def test_a_new_word_from_the_core_replaces_the_old_one_at_once(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie")).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            await link.next_of("observation.wake_word")
            await link.send_raw("intent.wake_word", setting("Nestor"), id="word-1")
            assert (await link.next_of("ack"))["payload"] == {"of": "word-1"}
            report = await link.next_of("observation.wake_word")
            assert report["payload"] == {"word": "Nestor", "engine": "keywords", "error": None}
            engines.room.append("Richie")  # the old word: nobody listens for it any more
            assert await said(core, link, engines, "Nestor") == {"by": "word", "word": "Nestor", "score": 0.9}
    assert engines.built == [("keywords", "Richie"), ("keywords", "Nestor")]


async def test_a_model_is_fetched_with_the_token_checked_and_kept_by_its_digest(tmp_path: Path) -> None:
    engines = Engines()
    async with Core(voice=True, wake=setting("Richie", MODEL)).serving() as core:
        core.models[DIGEST] = MODEL
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            report = await link.next_of("observation.wake_word")
            assert report["payload"] == {"word": "Richie", "engine": "model", "error": None}
            await link.send_raw("intent.wake_word", setting("Richie"), id="word-1")
            assert (await link.next_of("observation.wake_word"))["payload"]["engine"] == "keywords"
            await link.send_raw("intent.wake_word", setting("Richie", MODEL), id="word-2")
            assert (await link.next_of("observation.wake_word"))["payload"]["engine"] == "model"
    [(digest, authorization)] = core.fetched  # the second time, from the disk
    assert digest == DIGEST and authorization is not None and authorization.startswith("Bearer nst1_")
    assert engines.built == [("model", "Richie", MODEL.decode()), ("keywords", "Richie"),
                             ("model", "Richie", MODEL.decode())]  # fmt: skip
    assert (tmp_path / "cache" / "wake-models" / f"{DIGEST}.onnx").read_bytes() == MODEL


@pytest.mark.parametrize(
    ("served", "given", "why"),
    [(MODEL.upper(), setting("Richie", MODEL), "does not match its SHA-256"),
     (None, setting("Richie", MODEL), "404"),
     (MODEL + b" and more", setting("Richie", MODEL), "larger than"),
     (MODEL, setting("Richie", MODEL), "not a valid ONNX model")],
    ids=["a file that is not the model", "no such model on the core", "a larger file", "a model that cannot load"],
)  # fmt: skip
async def test_a_model_that_cannot_be_used_leaves_the_word_to_keywords_and_says_why(
    tmp_path: Path, served: bytes | None, given: dict[str, Any], why: str
) -> None:
    engines = Engines(broken_models=why == "not a valid ONNX model")
    async with Core(voice=True, wake=given).serving() as core:
        if served is not None:
            core.models[DIGEST] = served
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines)):
            link = await core.next_link()
            report = (await link.next_of("observation.wake_word"))["payload"]
            assert (report["word"], report["engine"]) == ("Richie", "keywords")
            assert why in report["error"]
            assert await said(core, link, engines, "Richie") == {"by": "word", "word": "Richie", "score": 0.9}
    kept = tmp_path / "cache" / "wake-models"
    assert [p.name for p in kept.iterdir()] == ([f"{DIGEST}.onnx"] if served == MODEL else []), "never kept unchecked"


async def test_a_word_it_cannot_listen_for_is_said_so(tmp_path: Path) -> None:
    async with Core(voice=True, wake=setting("東京")).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, Engines(unspellable=("東京",)))):
            report = (await (await core.next_link()).next_of("observation.wake_word"))["payload"]
    assert (report["engine"], "cannot spell" in report["error"]) == ("none", True)


async def test_without_engines_it_says_it_listens_for_no_word(tmp_path: Path) -> None:
    async with Core(voice=True, wake=setting("Richie", MODEL)).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, None)):
            report = (await (await core.next_link()).next_of("observation.wake_word"))["payload"]
    assert report == {"word": "Richie", "engine": "none", "error": None}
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
    assert first == again == {"word": "Richie", "engine": "keywords", "error": None}
    assert engines.built == [("keywords", "Richie")]


async def test_its_own_word_holds_until_the_core_gives_one(tmp_path: Path) -> None:
    engines = Engines()
    model = tmp_path / "jarvis.onnx"
    model.write_bytes(b"its own model")
    async with Core(voice=True).serving() as core:  # a core that gives no word
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines, wake_word="Jarvis",
                                  wake_model=model)):  # fmt: skip
            link = await core.next_link()
            assert await said(core, link, engines, "Jarvis") == {"by": "word", "word": "Jarvis", "score": 0.9}
            await link.send_raw("intent.wake_word", setting("Richie"), id="word-1")
            assert (await link.next_of("observation.wake_word"))["payload"]["word"] == "Richie"
    assert engines.built == [("model", "Jarvis", "its own model"), ("keywords", "Richie")]


async def test_its_own_model_missing_leaves_its_word_to_keywords(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    engines = Engines()
    async with Core(voice=True).serving() as core:
        uri = await core.enrollment()
        async with running(device(core, tmp_path, uri, engines, wake_word="Jarvis", wake_model=tmp_path / "gone.onnx")):
            assert await said(core, await core.next_link(), engines, "Jarvis") == {"by": "word", "word": "Jarvis",
                                                                                 "score": 0.9}  # fmt: skip
    assert engines.built == [("keywords", "Jarvis")]
    assert "gone.onnx" in caplog.text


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


def test_a_wake_word_needs_engines_and_a_model_its_word(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="engines"):
        satellite(tmp_path, source=Hum(), wake_word="Richie")
    with pytest.raises(ValueError, match="give the word"):
        satellite(tmp_path, source=Hum(), wake=Engines(), wake_model=tmp_path / "m.onnx")
    with pytest.raises(ValueError, match="give the microphone"):
        satellite(tmp_path, wake=Engines())
