"""What listens on the device while it sleeps (`pip install 'nestor-satellite[wake]'`), with permissive licences only:

- `KeywordWakeWord`: any word, with no training, by sherpa-onnx's open-vocabulary keyword spotting
  (https://github.com/k2-fsa/sherpa-onnx, Apache-2.0). Its default model, `KEYWORDS_MODEL`
  (sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01, Apache-2.0), was trained on English speech (GigaSpeech): a
  word is spelled in its English pieces, accents dropped ("Zoé" is heard as "Zoe"), and a name far from English may be
  missed or heard too often. It is downloaded once from sherpa-onnx's GitHub releases, checked against its SHA-256 and
  kept in the cache (`keywords_model`). Another keyword spotting model of sherpa-onnx with English pieces is a folder.
- `ModelWakeWord`: a model trained for one word by livekit-wakeword (https://github.com/livekit/livekit-wakeword,
  Apache-2.0), an ONNX file: fewer false wakes.
- `SileroVad`: Silero VAD (https://github.com/snakers4/silero-vad, MIT), run by pysilero-vad (MIT).

All read 16 kHz audio, which a satellite gives them (`DETECTION_RATE`); other rates are brought to it here. `Engines`
builds the first two for the household's word (`WakeEngines`); each runs ONNX Runtime, loaded only once a word is
listened for.
"""

import hashlib
import logging
import tarfile
import tempfile
import unicodedata
from pathlib import Path

import httpx
import numpy as np
from pysilero_vad import SileroVoiceActivityDetector

from nestor_satellite.resampling import Resampler
from nestor_satellite.wake import DETECTION_RATE, Detection, VoiceActivity, WakeEngines, WakeWord, cache_dir

logger = logging.getLogger(__name__)

KEYWORDS_MODEL = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
KEYWORDS_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{KEYWORDS_MODEL}.tar.bz2"
KEYWORDS_SHA256 = "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a"
KEYWORDS_SIZE = 17_626_723
WORD_START = "▁"  # how the keyword spotting model marks the start of a word


def keywords_model(cache: Path | None = None) -> Path:
    """The folder of the default keyword spotting model, downloaded into `cache` (by default the SDK's) the first
    time, and only once its SHA-256 is the expected one."""
    folder = (cache or cache_dir()) / KEYWORDS_MODEL
    if folder.is_dir():
        return folder
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as work:
        archive = Path(work) / "model.tar.bz2"
        logger.info("downloading the keyword spotting model %s", KEYWORDS_URL)
        digest = hashlib.sha256()
        with httpx.stream("GET", KEYWORDS_URL, follow_redirects=True, timeout=60) as response, archive.open("wb") as f:
            response.raise_for_status()
            for chunk in response.iter_bytes():
                digest.update(chunk)
                f.write(chunk)
                if f.tell() > KEYWORDS_SIZE:
                    raise ValueError(f"{KEYWORDS_URL} is larger than the expected model")
        if digest.hexdigest() != KEYWORDS_SHA256:
            raise ValueError(f"{KEYWORDS_URL} is not the expected model (SHA-256 {digest.hexdigest()})")
        with tarfile.open(archive) as tar:
            tar.extractall(work, filter="data")
        try:
            (Path(work) / KEYWORDS_MODEL).rename(folder)  # whole or not at all
        except OSError:
            if not folder.is_dir():
                raise  # else another process put it there first
    return folder


def spell(word: str, tokens: Path) -> str:
    """`word` in the model's pieces (`tokens.txt`: a piece and its id a line): accents dropped, upper-cased, each word
    marked as one and cut longest piece first, e.g. "hey jarvis" is `▁HE Y ▁JA R VI S` for the default model."""
    known = {line.split()[0] for line in tokens.read_text().splitlines() if line.strip()}
    plain = "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c)).upper()
    pieces: list[str] = []
    for part in plain.replace("-", " ").split():
        rest = WORD_START + part
        while rest:
            piece = next((rest[:end] for end in range(len(rest), 0, -1) if rest[:end] in known), None)
            if piece is None:
                raise ValueError(f"the keyword spotting model cannot spell {word!r}")
            pieces.append(piece)
            rest = rest[len(piece) :]
    if not pieces:
        raise ValueError(f"the keyword spotting model cannot spell {word!r}")
    return " ".join(pieces)


class KeywordWakeWord(WakeWord):
    """A word spotted by sherpa-onnx. It tells no probability, only that every piece of the word cleared its
    threshold: that threshold is the score sent with the wake, a lower bound."""

    # Measured on the recording of "Hey Jarvis, turn on the lights." (tests/audio): spotted 0.42 s after the word ends.
    delay_s = 0.5
    threshold = 0.25  # sherpa-onnx's own

    def __init__(self, word: str, folder: Path) -> None:
        """`word` as people say it; `folder`: a sherpa-onnx keyword spotting model (its encoder, decoder and joiner in
        ONNX, the int8 ones when there are both, and `tokens.txt`)."""
        from sherpa_onnx import KeywordSpotter

        self.word = word
        tokens = folder / "tokens.txt"
        if not tokens.is_file():
            raise ValueError(f"{folder} is not a keyword spotting model: no tokens.txt")
        keywords = f"{spell(word, tokens)} @{'_'.join(word.split())}"
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as listed:  # the spotter reads its words from a file
            listed.write(keywords + "\n")
            listed.flush()
            self._spotter = KeywordSpotter(tokens=str(tokens), encoder=_part(folder, "encoder"),
                                           decoder=_part(folder, "decoder"), joiner=_part(folder, "joiner"),
                                           keywords_file=listed.name, keywords_threshold=self.threshold,
                                           num_threads=1)  # fmt: skip
        self._stream = self._spotter.create_stream()
        self._down = Resampler(DETECTION_RATE)

    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        samples = np.frombuffer(self._down(pcm, sample_rate), np.int16).astype(np.float32) / 32768
        self._stream.accept_waveform(DETECTION_RATE, samples)
        found = None
        while self._spotter.is_ready(self._stream):
            self._spotter.decode_stream(self._stream)
            if self._spotter.get_result(self._stream):
                self._spotter.reset_stream(self._stream)
                found = Detection(self.word, self.threshold)
        return found

    def reset(self) -> None:
        self._stream = self._spotter.create_stream()
        self._down = Resampler(DETECTION_RATE)


def _part(folder: Path, part: str) -> str:
    """The model file of `part` (encoder, decoder, joiner) in `folder`: its int8 version when there is one."""
    found = sorted(folder.glob(f"{part}*.onnx"), key=lambda path: (not path.name.endswith(".int8.onnx"), path.name))
    if not found:
        raise ValueError(f"{folder} is not a keyword spotting model: no {part}")
    return str(found[0])


class ModelWakeWord(WakeWord):
    """A word heard by a livekit-wakeword model trained for it."""

    # Measured on livekit-wakeword's own recording of "Hey LiveKit": heard 0.04 s after the word ends (80 ms steps).
    delay_s = 0.3
    threshold = 0.5  # livekit-wakeword's: calibrated to about one false wake every two hours

    def __init__(self, word: str, path: Path) -> None:
        """`word` as people say it; `path`: the model trained for it (`.onnx`)."""
        from livekit.wakeword import WakeWordModel

        self.word = word
        try:
            self._model = WakeWordModel([path])
        except (FileNotFoundError, ValueError) as error:
            raise ValueError(str(error)) from None
        self._down = Resampler(DETECTION_RATE)

    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        scores = self._model.predict(np.frombuffer(self._down(pcm, sample_rate), np.int16))
        score = max(scores.values(), default=0.0)
        if score < self.threshold:
            return None
        self._model.reset()
        return Detection(self.word, min(score, 1.0))

    def reset(self) -> None:
        self._model.reset()
        self._down = Resampler(DETECTION_RATE)


class Engines(WakeEngines):
    """Keyword spotting by sherpa-onnx, models by livekit-wakeword."""

    def __init__(self, *, keywords_model: Path | None = None, cache: Path | None = None) -> None:
        """`keywords_model`: the folder of a sherpa-onnx keyword spotting model; by default `KEYWORDS_MODEL`,
        downloaded into `cache` (by default the SDK's) the first time a word is spotted."""
        self._folder, self._cache = keywords_model, cache

    def keywords(self, word: str) -> WakeWord:
        if self._folder is None:
            self._folder = keywords_model(self._cache)
        return KeywordWakeWord(word, self._folder)

    def model(self, word: str, path: Path) -> WakeWord:
        return ModelWakeWord(word, path)


class SileroVad(VoiceActivity):
    def __init__(self, threshold: float = 0.5) -> None:
        """`threshold`: the probability of speech from which a frame is speech, from 0 to 1."""
        self.threshold = threshold
        self._model = SileroVoiceActivityDetector()
        self._down = Resampler(DETECTION_RATE)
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
        self._down = Resampler(DETECTION_RATE)
        self._waiting.clear()
        self._speech = False
