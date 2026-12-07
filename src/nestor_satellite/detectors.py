"""What listens on the device while it sleeps (`pip install 'nestor-satellite[wake]'`), with permissive licences only:

- `MicroWakeWord`: a wake word of microWakeWord (https://github.com/kahrendt/microWakeWord), run by pymicro-wakeword
  (Apache-2.0) on TensorFlow Lite. Its built-in models (`hey_jarvis`, `okay_nabu`, `hey_mycroft`, `alexa`) are those of
  https://github.com/esphome/micro-wake-word-models, Apache-2.0; another one is the path to its JSON file.
- `SileroVad`: Silero VAD (https://github.com/snakers4/silero-vad, MIT), run by pysilero-vad (MIT).

Both read 16 kHz audio: the microphone's frames are brought down to it here, whatever its rate.
"""

from pathlib import Path

from av import AudioFrame, AudioResampler
from pymicro_wakeword import MicroWakeWord as Engine
from pymicro_wakeword import MicroWakeWordFeatures, Model
from pysilero_vad import SileroVoiceActivityDetector

from nestor_satellite.wake import Detection, VoiceActivity, WakeWord
from nestor_satellite.wire import WORD_MAX

RATE = 16_000
BUILT_IN = tuple(model.value for model in Model)


class MicroWakeWord(WakeWord):
    # Measured on synthetic voices (Kokoro, macOS): detected 0 to 0.24 s after the end of "Hey Jarvis".
    delay_s = 0.3

    def __init__(self, model: str | Path = "hey_jarvis", *, threshold: float | None = None) -> None:
        """`model`: a built-in model's name, or the path to a microWakeWord JSON file (its `.tflite` next to it).
        `threshold`: the probability above which the word is heard, from 0 to 1; by default the model's own."""
        if str(model) in BUILT_IN:
            self._engine = Engine.from_builtin(Model(str(model)))
        elif Path(model).suffix == ".json" and Path(model).is_file():
            self._engine = Engine.from_config(Path(model))
        else:
            raise ValueError(f"no wake word model {model}: one of {', '.join(BUILT_IN)}, or a microWakeWord JSON file")
        if threshold is not None and not 0 < threshold < 1:
            raise ValueError("a wake word threshold is between 0 and 1")
        self.word = self._engine.wake_word
        if not 0 < len(self.word) <= WORD_MAX:
            raise ValueError(f"the model's wake word holds 1 to {WORD_MAX} characters")
        self.threshold = self._engine.probability_cutoff if threshold is None else threshold
        self._features = MicroWakeWordFeatures()
        self._down = Downsampler()

    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        for features in self._features.process_streaming(self._down(pcm, sample_rate)):
            probability = self._engine.process_streaming_prob(features)
            if probability is not None and probability > self.threshold:
                return Detection(self.word, min(probability, 1.0))
        return None

    def reset(self) -> None:
        self._engine.reset()
        self._features.reset()
        self._down = Downsampler()


class SileroVad(VoiceActivity):
    def __init__(self, threshold: float = 0.5) -> None:
        """`threshold`: the probability of speech from which a frame is speech, from 0 to 1."""
        self.threshold = threshold
        self._model = SileroVoiceActivityDetector()
        self._down = Downsampler()
        self._waiting = bytearray()  # Silero reads 32 ms at a time: what is left of the frames until then
        self._speech = False

    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        self._waiting += self._down(pcm, sample_rate)
        size = self._model.chunk_bytes()
        while len(self._waiting) >= size:
            self._speech = self._model(bytes(self._waiting[:size])) >= self.threshold
            del self._waiting[:size]
        return self._speech

    def reset(self) -> None:
        self._model.reset()
        self._down = Downsampler()
        self._waiting.clear()
        self._speech = False


class Downsampler:
    """16-bit mono PCM at any rate brought to 16 kHz, chunk after chunk, by libswresample (PyAV): filtered across the
    chunks' edges."""

    def __init__(self) -> None:
        self._resampler: AudioResampler | None = None
        self._rate = 0

    def __call__(self, pcm: bytes, sample_rate: int) -> bytes:
        if sample_rate == RATE:
            return pcm
        if self._resampler is None or sample_rate != self._rate:
            self._resampler, self._rate = AudioResampler(format="s16", layout="mono", rate=RATE), sample_rate
        frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.planes[0].update(pcm)
        frame.sample_rate = sample_rate
        resampled = self._resampler.resample(frame)
        return b"".join(bytes(out.planes[0])[: out.samples * 2] for out in resampled)
