"""The `wake` extra's engines on recorded speech (`tests/audio`, see its LICENSE), as a 48 kHz microphone gives it."""

import asyncio
import json
import shutil
import wave
from array import array
from pathlib import Path

import pymicro_wakeword
import pytest
from av import AudioFrame, AudioResampler

from nestor_satellite import AudioSource
from nestor_satellite.detectors import MicroWakeWord, SileroVad
from nestor_satellite.i18n import Messages
from nestor_satellite.wake import WakeGate

AUDIO = Path(__file__).parent / "audio"
FRAME = 960 * 2  # 20 ms at 48 kHz


def recorded(name: str, rate: int = 48_000) -> list[bytes]:
    """A clip at `rate` between half a second of silence before and a second after, in 20 ms frames."""
    with wave.open(str(AUDIO / name)) as clip:
        pcm = clip.readframes(clip.getnframes())
    frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
    frame.planes[0].update(pcm)
    frame.sample_rate = 16_000
    resampler = AudioResampler(format="s16", layout="mono", rate=rate)
    out = b"".join(bytes(f.planes[0])[: f.samples * 2] for f in [*resampler.resample(frame), *resampler.resample(None)])
    size = rate // 50 * 2
    audio = bytes(rate) + out + bytes(rate * 2)
    return [audio[i : i + size] for i in range(0, len(audio) - size + 1, size)]


@pytest.mark.parametrize("rate", [48_000, 44_100, 22_050, 16_000])
def test_hey_jarvis_is_heard_once_right_after_it_is_said(rate: int) -> None:
    word = MicroWakeWord()
    heard = [
        (i, found) for i, pcm in enumerate(recorded("hey-jarvis-lights.wav", rate)) if (found := word.hear(pcm, rate))
    ]
    assert len(heard) >= 1
    at, found = heard[0]
    assert (found.word, found.score >= word.threshold) == ("Hey Jarvis", True)
    assert 0.5 + 0.6 < at * 0.02 < 0.5 + 1.2, "after the word, before the end of the sentence"


def test_other_speech_does_not_wake_it() -> None:
    word = MicroWakeWord("hey_jarvis", threshold=0.9)
    assert not [pcm for pcm in recorded("garden.wav") if word.hear(pcm, 48_000)]


def test_a_wake_word_model_of_its_own_is_read_from_its_microwakeword_file(tmp_path: Path) -> None:
    models = Path(pymicro_wakeword.__file__).parent / "models"
    for name in ("okay_nabu.json", "okay_nabu.tflite"):
        shutil.copy(models / name, tmp_path / name)
    word = MicroWakeWord(tmp_path / "okay_nabu.json")
    assert word.word == "Okay Nabu"
    assert not [pcm for pcm in recorded("hey-jarvis-lights.wav") if word.hear(pcm, 48_000)], "another word"


def test_a_wake_word_model_is_built_in_or_a_microwakeword_file(tmp_path: Path) -> None:
    for model in ("hey_siri", tmp_path / "missing.json"):
        with pytest.raises(ValueError, match="hey_jarvis"):
            MicroWakeWord(model)
    with pytest.raises(ValueError, match="between 0 and 1"):
        MicroWakeWord(threshold=1.5)


@pytest.mark.parametrize("named", ["", "x" * 65], ids=["no word", "too long a word"])
def test_a_model_whose_word_cannot_be_reported_is_refused(tmp_path: Path, named: str) -> None:
    models = Path(pymicro_wakeword.__file__).parent / "models"
    config = json.loads((models / "okay_nabu.json").read_text())
    (tmp_path / "custom.json").write_text(json.dumps(config | {"wake_word": named}))
    shutil.copy(models / config["model"], tmp_path / config["model"])
    with pytest.raises(ValueError, match="1 to 64 characters"):
        MicroWakeWord(tmp_path / "custom.json")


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
    gate = WakeGate(clip, word=MicroWakeWord(), vad=SileroVad(),
                    send=lambda _capability, message: sent.append(message["type"]) or True,
                    changed=lambda _state: woke.append(clip.said), messages=Messages("en"),
                    unreachable=lambda: None)  # fmt: skip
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
