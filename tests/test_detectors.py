"""The `wake` extra's engines on recorded speech (`tests/audio`, see its LICENSE), as a 48 kHz microphone gives it. The
keyword spotting model is the SDK's default one, downloaded the way a satellite does; the trained one is
livekit-wakeword's published hey_jarvis model (Apache-2.0), downloaded once and checked."""

import asyncio
import hashlib
import wave
from array import array
from pathlib import Path

import httpx
import pytest

from nestor_satellite import AudioSource, Detection, ModelFile, WakeSpec, WakeWord, detectors
from nestor_satellite.detectors import (
    KEYWORDS_DELAY_S,
    LIVEKIT_FORMAT,
    TRAINED_DELAY_S,
    Keywords,
    KeywordWakeWord,
    SileroVad,
    TrainedWakeWord,
    keywords_model,
    span,
    spell,
    threshold,
    tuning,
)
from nestor_satellite.i18n import Messages
from nestor_satellite.resampling import Resampler
from nestor_satellite.wake import DETECTION_RATE, ONSET, WakeGate, cache_dir

AUDIO = Path(__file__).parent / "audio"
FRAME = 960 * 2  # 20 ms at 48 kHz
HEY_JARVIS = "https://github.com/livekit/livekit-wakeword/releases/download/v2.2.0/hey_jarvis.onnx"
HEY_JARVIS_SHA256 = "8b554c50809888ac14f67fa21acc3bd85e58f5678ee4f2be5d0041f9a2e62843"


def recorded(name: str, rate: int = 48_000) -> list[bytes]:
    """A clip at `rate` between half a second of silence before and a second after, in 20 ms frames."""
    with wave.open(str(AUDIO / name)) as clip:  # a name in tests/audio, or a path
        pcm, recorded_at = clip.readframes(clip.getnframes()), clip.getframerate()
    resampler = Resampler(rate)
    out = resampler(pcm, recorded_at) + resampler.flush()
    size = rate // 50 * 2
    audio = bytes(rate) + out + bytes(rate * 2)
    return [audio[i : i + size] for i in range(0, len(audio) - size + 1, size)]


@pytest.fixture(scope="module")
def keywords() -> Path:
    return keywords_model()  # downloaded once into the SDK's cache, as a satellite does


@pytest.fixture(scope="module")
def hey_jarvis() -> ModelFile:
    """livekit-wakeword's model for "Hey Jarvis", as the core would serve one: downloaded once, checked."""
    path = cache_dir() / "tests" / f"hey_jarvis-{HEY_JARVIS_SHA256[:12]}.onnx"
    if not path.is_file():
        model = httpx.get(HEY_JARVIS, follow_redirects=True, timeout=60).raise_for_status().content
        assert hashlib.sha256(model).hexdigest() == HEY_JARVIS_SHA256
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(model)
    return ModelFile(LIVEKIT_FORMAT, path)


def word_start(frames: list[bytes]) -> int:
    return next(i for i, pcm in enumerate(frames) if loud(pcm))


def word_end(frames: list[bytes]) -> int:
    """The first quiet frame after the first word: the breath between "Hey Jarvis" and "turn on the lights"."""
    return next(i for i in range(word_start(frames), len(frames)) if not loud(frames[i]))


def heard(word: WakeWord, frames: list[bytes], rate: int = 48_000) -> list[tuple[int, Detection]]:
    return [(i, found) for i, pcm in enumerate(frames) if (found := word.hear(pcm, rate))]


@pytest.mark.parametrize("rate", [48_000, 44_100, 16_000])
def test_any_word_is_spotted_once_right_after_it_is_said(keywords: Path, rate: int) -> None:
    word = KeywordWakeWord(WakeSpec("Hey Jarvis"), keywords)
    frames = recorded("hey-jarvis-lights.wav", rate)
    [(at, found)] = heard(word, frames, rate)
    assert (found.word, found.score) == ("Hey Jarvis", 0.25)
    assert word_start(frames) >= at - word.span_s / 0.02 and at > word_end(frames), "the word whole"


def test_a_variant_said_wakes_it_as_the_households_word(keywords: Path) -> None:
    word = KeywordWakeWord(WakeSpec("Nestor", variants=("hey jarvis", "東京")), keywords)
    assert [found.word for _, found in heard(word, recorded("hey-jarvis-lights.wav"))] == ["Nestor"]


def test_other_speech_or_another_word_does_not_wake_it(keywords: Path) -> None:
    assert not heard(KeywordWakeWord(WakeSpec("hey jarvis"), keywords), recorded("garden.wav"))
    assert not heard(KeywordWakeWord(WakeSpec("Nestor"), keywords), recorded("hey-jarvis-lights.wav"))


@pytest.mark.parametrize(
    ("spec", "keywords_s", "trained_s"),
    [(WakeSpec("Richie"), "1.280", "1.130"), (WakeSpec("Hey Jarvis"), "1.670", "1.520"),
     (WakeSpec("Richie", variants=("Ritchie", "Hey Richie")), "1.670", "1.520")],
    ids=["a short word", "two words, letters only", "its longest spelling"],
)  # fmt: skip
def test_the_word_sent_whole_spans_its_longest_spelling_as_in_every_sdk(
    spec: WakeSpec, keywords_s: str, trained_s: str
) -> None:
    """The engine's delay (0.5 s spotted, 0.35 s trained) plus 0.13 s a letter of the longest spelling."""
    assert (f"{span(spec, KEYWORDS_DELAY_S):.3f}", f"{span(spec, TRAINED_DELAY_S):.3f}") == (keywords_s, trained_s)


@pytest.mark.parametrize(
    ("sensitivity", "boost", "threshold"),
    [(0.0, "0.500", "0.450"), (0.5, "1.000", "0.250"), (1.0, "1.500", "0.050")],
)
def test_the_sensitivity_sets_every_keywords_boost_and_threshold_as_in_every_sdk(
    keywords: Path, sensitivity: float, boost: str, threshold: str
) -> None:
    """boost = 0.5 + s, threshold = 0.45 - 0.4 s: sherpa-onnx's defaults at 0.5, written with 3 decimals."""
    assert tuple(f"{value:.3f}" for value in tuning(sensitivity)) == (boost, threshold)
    lines = detectors.keywords(WakeSpec("Nestor", ("NESTOR", "Nestore"), sensitivity), keywords / "tokens.txt")
    assert lines == [f"▁NE S T OR :{boost} #{threshold} @Nestor", f"▁NE S T OR E :{boost} #{threshold} @Nestor"], (
        "one line per distinct spelling, labelled with the word"
    )


def test_a_word_is_spelled_without_its_accents_and_one_it_cannot_spell_is_refused(keywords: Path) -> None:
    assert spell("Zoé", keywords / "tokens.txt") == spell("ZOE", keywords / "tokens.txt")
    assert spell("hey jarvis", keywords / "tokens.txt") == "▁HE Y ▁JA R VI S"
    for punctuated in ("Jean-Luc", "Jean.Luc", "jean, luc!"):
        assert spell(punctuated, keywords / "tokens.txt") == "▁JE AN ▁ LU C", "split into words at punctuation"
    for word in ("東京", "R2-D2"):
        with pytest.raises(ValueError, match="cannot spell"):
            KeywordWakeWord(WakeSpec(word, variants=("Richie",)), keywords)


def test_a_downloaded_keyword_spotting_model_that_is_not_the_expected_one_is_never_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "https://raw.githubusercontent.com/k2-fsa/sherpa-onnx/8ae312c41df3511fee4c730dc4a59e45a3a6b818/LICENSE"
    monkeypatch.setattr(detectors, "KEYWORDS_URL", other)  # 11 kB: any other file
    with pytest.raises(ValueError, match="not the expected model"):
        keywords_model(tmp_path)
    monkeypatch.setattr(detectors, "KEYWORDS_SIZE", 1000)
    with pytest.raises(ValueError, match="larger than the expected model"):
        keywords_model(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_keywords_engine_takes_the_default_model_from_the_cache() -> None:
    assert heard(Keywords()(WakeSpec("Hey Jarvis")), recorded("hey-jarvis-lights.wav"))


def test_silero_tells_speech_from_silence() -> None:
    vad = SileroVad()
    said = [vad.speech(pcm, 48_000) for pcm in recorded("garden.wav")]
    assert not any(said[:20]), "the silence before"
    assert sum(said[30:120]) > 60, "the sentence"
    assert not any(said[-20:]), "the silence after"


@pytest.mark.parametrize("clip", ["garden.wav", "hey-jarvis-lights.wav"])
def test_silero_tells_speech_as_soon_as_its_first_step_of_speech_ends(clip: str) -> None:
    """A 32 ms step is told when it ends: at most two 20 ms frames after the first sound, well within what a
    satellite keeps before speech (`ONSET`)."""
    frames = recorded(clip)
    vad = SileroVad()
    said = [vad.speech(pcm, 48_000) for pcm in frames]
    first = next(i for i, pcm in enumerate(frames) if loud(pcm))
    assert not any(said[:first]), "nothing before the first sound"
    assert said.index(True) - first <= 2 < ONSET


class Clip(AudioSource):
    """A microphone that says the clip, then silence."""

    def __init__(self, frames: list[bytes]) -> None:
        self.frames, self.said = frames, 0

    async def read(self) -> bytes:
        await asyncio.sleep(0)
        self.said += 1
        return self.frames[self.said - 1] if self.said <= len(self.frames) else bytes(FRAME)


def loud(pcm: bytes) -> bool:
    samples = array("h", pcm)
    return max(max(samples), -min(samples)) > 300


async def test_said_in_one_breath_the_word_goes_whole_and_no_sound_after_it_is_lost() -> None:
    frames = recorded("hey-jarvis-lights.wav")
    clip, sent, woke = Clip(frames), [], []
    gate = WakeGate(clip, word=KeywordWakeWord(WakeSpec("Hey Jarvis"), keywords_model()), vad=SileroVad(),
                    send=lambda _capability, message: sent.append(message["type"]) or True,
                    changed=lambda _state: woke.append(clip.said), messages=Messages("en"),
                    unreachable=lambda: None, resample=Resampler(DETECTION_RATE))  # fmt: skip
    hearing = asyncio.create_task(gate.run())
    await gate.read()  # an audio connection reads the gate
    async with asyncio.timeout(30):  # a guard, not a measure: the first inferences are slow on a busy machine
        while not woke:
            await asyncio.sleep(0)
        out = [await gate.read() for _ in range(150)]
    hearing.cancel()
    assert sent[-1:] == ["observation.wake"], "people spoke, then the word"
    detected, end = woke[0] - 1, max(i for i, pcm in enumerate(frames) if loud(pcm))
    assert any(loud(pcm) for pcm in frames[word_end(frames) : detected]), "the word was heard as the sentence went on"
    lost = [i for i in range(word_start(frames), end + 1) if loud(frames[i]) and frames[i] not in out]
    assert lost == [], "the word whole, and every sound after it"
    assert [frames.index(pcm) for pcm in out if loud(pcm)] == sorted({frames.index(pcm) for pcm in out if loud(pcm)})


@pytest.mark.parametrize("rate", [48_000, 44_100, 16_000])
def test_the_word_its_model_was_trained_for_is_heard_once_right_after_it_is_said(
    hey_jarvis: ModelFile, rate: int
) -> None:
    word = TrainedWakeWord(WakeSpec("Hey Jarvis", model=hey_jarvis))
    frames = recorded("hey-jarvis-lights.wav", rate)
    [(at, found)] = heard(word, frames, rate)
    assert found.word == "Hey Jarvis" and found.score >= threshold(0.5)
    assert word_start(frames) >= at - word.span_s / 0.02 and at > word_end(frames), "the word whole"


def test_a_trained_model_is_not_woken_by_other_sounds(hey_jarvis: ModelFile) -> None:
    assert not heard(TrainedWakeWord(WakeSpec("Hey Jarvis", model=hey_jarvis)), recorded("garden.wav"))


@pytest.mark.parametrize(("sensitivity", "score"), [(0.0, "0.900"), (0.5, "0.500"), (1.0, "0.100")])
def test_the_sensitivity_sets_the_score_a_trained_model_must_reach(sensitivity: float, score: str) -> None:
    assert f"{threshold(sensitivity):.3f}" == score


def test_a_model_of_another_format_or_not_a_streaming_model_is_refused(hey_jarvis: ModelFile, keywords: Path) -> None:
    """Refused, the device spots the word by keywords instead (`nestor_satellite.wake_word`)."""
    with pytest.raises(ValueError, match="needs a livekit-v2 model"):
        TrainedWakeWord(WakeSpec("Hey Jarvis", model=ModelFile("openwakeword", hey_jarvis.path)))
    encoder = next(keywords.glob("encoder*.onnx"))
    with pytest.raises(ValueError, match="not a streaming wake word model"):
        TrainedWakeWord(WakeSpec("Hey Jarvis", model=ModelFile(LIVEKIT_FORMAT, encoder)))
