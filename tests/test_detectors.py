"""The `wake` extra's engines on recorded speech (`tests/audio`, see its LICENSE, and livekit-wakeword's recordings, see
`downloads`), as a 48 kHz microphone gives it."""

import asyncio
import wave
from array import array
from pathlib import Path

import pytest

from nestor_satellite import AudioSource, Detection, WakeWord, detectors
from nestor_satellite.detectors import Engines, KeywordWakeWord, ModelWakeWord, SileroVad, keywords_model, spell
from nestor_satellite.i18n import Messages
from nestor_satellite.resampling import Resampler
from nestor_satellite.wake import DETECTION_RATE, WakeGate

from .downloads import HEY_LIVEKIT, LIVEKIT, NOT_SAID, SAID, fetched

AUDIO = Path(__file__).parent / "audio"
FRAME = 960 * 2  # 20 ms at 48 kHz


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


def word_end(frames: list[bytes]) -> int:
    """The first quiet frame after the first word: the breath between "Hey Jarvis" and "turn on the lights"."""
    start = next(i for i, pcm in enumerate(frames) if loud(pcm))
    return next(i for i in range(start, len(frames)) if not loud(frames[i]))


def heard(word: WakeWord, frames: list[bytes], rate: int = 48_000) -> list[tuple[int, Detection]]:
    return [(i, found) for i, pcm in enumerate(frames) if (found := word.hear(pcm, rate))]


@pytest.mark.parametrize("rate", [48_000, 44_100, 16_000])
def test_any_word_is_spotted_once_right_after_it_is_said(keywords: Path, rate: int) -> None:
    word = KeywordWakeWord("Hey Jarvis", keywords)
    frames = recorded("hey-jarvis-lights.wav", rate)
    [(at, found)] = heard(word, frames, rate)
    assert (found.word, found.score) == ("Hey Jarvis", KeywordWakeWord.threshold)
    assert word_end(frames) < at <= word_end(frames) + KeywordWakeWord.delay_s / 0.02, "within its delay"


def test_other_speech_or_another_word_does_not_wake_it(keywords: Path) -> None:
    assert not heard(KeywordWakeWord("hey jarvis", keywords), recorded("garden.wav"))
    assert not heard(KeywordWakeWord("Nestor", keywords), recorded("hey-jarvis-lights.wav"))


def test_a_word_is_spelled_without_its_accents_and_one_it_cannot_spell_is_refused(keywords: Path) -> None:
    assert spell("Zoé", keywords / "tokens.txt") == spell("ZOE", keywords / "tokens.txt")
    assert spell("hey jarvis", keywords / "tokens.txt") == "▁HE Y ▁JA R VI S"
    for word in ("東京", "R2-D2", "  "):
        with pytest.raises(ValueError, match="cannot spell"):
            KeywordWakeWord(word, keywords)


def test_a_downloaded_keyword_spotting_model_that_is_not_the_expected_one_is_never_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(detectors, "KEYWORDS_URL", f"{LIVEKIT}/{NOT_SAID[0]}")  # 64 kB: any other file
    with pytest.raises(ValueError, match="not the expected model"):
        keywords_model(tmp_path)
    monkeypatch.setattr(detectors, "KEYWORDS_SIZE", 1000)
    with pytest.raises(ValueError, match="larger than the expected model"):
        keywords_model(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_engines_build_a_word_by_keywords_and_by_its_model() -> None:
    engines = Engines()  # the default keyword spotting model, from the SDK's cache
    assert heard(engines.keywords("Hey Jarvis"), recorded("hey-jarvis-lights.wav"))
    assert heard(engines.model("Hey LiveKit", fetched(HEY_LIVEKIT)), recorded(str(fetched(SAID))))


def test_a_folder_that_is_no_keyword_spotting_model_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a keyword spotting model"):
        KeywordWakeWord("Nestor", tmp_path)


def test_the_word_a_model_was_trained_for_wakes_it_and_other_speech_does_not() -> None:
    model = fetched(HEY_LIVEKIT)
    said, not_said = (recorded(str(fetched(clip))) for clip in (SAID, NOT_SAID))
    word = ModelWakeWord("Hey LiveKit", model)
    [(at, found)] = heard(word, said)
    end = max(i for i, pcm in enumerate(said) if loud(pcm)) + 1  # "Hey LiveKit" alone
    assert end <= at <= end + ModelWakeWord.delay_s / 0.02, "within its delay"
    assert found.word == "Hey LiveKit" and ModelWakeWord.threshold <= found.score <= 1
    word.reset()
    assert not heard(word, not_said)


def test_a_file_that_is_no_wake_word_model_is_refused(tmp_path: Path) -> None:
    (tmp_path / "model.onnx").write_bytes(b"not a model")
    for path in (tmp_path / "model.onnx", tmp_path / "missing.onnx"):
        with pytest.raises(ValueError):
            ModelWakeWord("Nestor", path)


def test_silero_tells_speech_from_silence() -> None:
    vad = SileroVad()
    said = [vad.speech(pcm, 48_000) for pcm in recorded("garden.wav")]
    assert not any(said[:20]), "the silence before"
    assert sum(said[30:120]) > 60, "the sentence"
    assert not any(said[-20:]), "the silence after"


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


async def test_said_in_one_breath_no_sound_after_the_word_is_lost() -> None:
    frames = recorded("hey-jarvis-lights.wav")
    clip, sent, woke = Clip(frames), [], []
    gate = WakeGate(clip, word=KeywordWakeWord("Hey Jarvis", keywords_model()), vad=SileroVad(),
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
    after_word = max(i for i in range(detected) if not loud(frames[i]))  # the breath between "Jarvis" and "turn"
    assert any(loud(pcm) for pcm in frames[after_word:detected]), "the word was heard after the sentence went on"
    lost = [i for i in range(after_word, end + 1) if loud(frames[i]) and frames[i] not in out]
    assert lost == [], "every sound after the word"
    assert [frames.index(pcm) for pcm in out if loud(pcm)] == sorted({frames.index(pcm) for pcm in out if loud(pcm)})
