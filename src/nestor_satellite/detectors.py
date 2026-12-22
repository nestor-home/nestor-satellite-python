"""What listens on the device while it sleeps (`pip install 'nestor-satellite[wake]'`), with permissive licences only:

- `Keywords`: any word, with no training, by sherpa-onnx's keyword spotting (https://github.com/k2-fsa/sherpa-onnx,
  Apache-2.0). It does not transcribe: the word and each variant are spelled into the model's pieces, and its
  transducer searches the audio for those sequences only, each with a boosting score and a trigger threshold that
  follow the sensitivity (`tuning`). Its default model, `KEYWORDS_MODEL`
  (sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01, Apache-2.0), was trained on English speech (GigaSpeech): a
  word is spelled in its English pieces, accents dropped ("Zoé" is heard as "Zoe"), and a name far from English may be
  missed or heard too often; variants ("Ritchie" for "Richie") help. It is downloaded once from sherpa-onnx's GitHub
  releases, checked against its size and SHA-256 and kept in the cache (`keywords_model`). Another keyword spotting
  model of sherpa-onnx is a folder.
- `TrainedWakeWord`: a model trained for the word with livekit-wakeword 2 (https://github.com/livekit/livekit-wakeword,
  Apache-2.0), format `livekit-v2`: one streaming ONNX file run by its runtime on ONNX Runtime, 80 ms at a
  time, that scores how sure it is the word just ended. The core serves it once someone gave it for the household's
  word; it hears that word only, not its variants.
- `SileroVad`: Silero VAD v6.3 (https://github.com/snakers4/silero-vad, MIT), run by ONNX Runtime (MIT). Its 1.2 MB
  model ships in the SDK's wheel (`silero/`), a data file a wheel cannot keep for an extra: nothing to download.

All run with one thread: they are called on the event loop for every frame, and a small model gains nothing from more
threads, while waiting for them on a busy machine held the loop for seconds. All read 16 kHz audio, which a satellite
gives them (`DETECTION_RATE`); other rates are brought to it here. `ENGINES` gives `WakeEngines` the engine of each
model format that ships: another format's engine is added to `WakeEngines(models=...)` by its name.
"""

import hashlib
import logging
import tarfile
import tempfile
import unicodedata
from pathlib import Path
from typing import cast

import httpx
import numpy as np
from sherpa_onnx import KeywordSpotter

from nestor_satellite.resampling import Resampler
from nestor_satellite.wake import DETECTION_RATE, Detection, VoiceActivity, WakeSpec, WakeWord, cache_dir

logger = logging.getLogger(__name__)

KEYWORDS_MODEL = "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
KEYWORDS_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/{KEYWORDS_MODEL}.tar.bz2"
KEYWORDS_SHA256 = "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a"
KEYWORDS_SIZE = 17_626_723
SILERO_MODEL = Path(__file__).parent / "silero" / "silero_vad.onnx"
SILERO_STEP = 512  # the samples Silero reads at a time (32 ms)
SILERO_CONTEXT = 64  # and the end of the step before, given with each step
FULL_SCALE = np.float32(1 / 32768)  # 16-bit samples to Silero's -1 to 1
WORD_START = "▁"  # how the keyword spotting model marks the start of a word
LIVEKIT_FORMAT = "livekit-v2"  # a model trained with livekit-wakeword 2: one streaming ONNX file


def keywords_model(cache: Path | None = None) -> Path:
    """The folder of the default keyword spotting model, downloaded into `cache` (by default the SDK's) the first
    time, and only once its SHA-256 is the expected one."""
    folder = (cache or cache_dir()) / KEYWORDS_MODEL
    if folder.is_dir():
        return folder
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as work:
        archive = Path(work) / "model.tar.bz2"
        logger.info("downloading %s", KEYWORDS_URL)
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


def tuning(sensitivity: float) -> tuple[float, float]:
    """The boosting score and the trigger threshold of every keyword for a `sensitivity` from 0 to 1, the same in
    every Nestor SDK: boost = 0.5 + s (0.5 to 1.5), threshold = 0.45 - 0.4 s (0.45 to 0.05). At 0.5 they are
    sherpa-onnx's defaults (1.0 and 0.25). A higher boost favours the keyword's path in the search, a lower threshold
    asks less of each of its pieces: both wake more easily."""
    if not 0 <= sensitivity <= 1:
        raise ValueError("a sensitivity is from 0 to 1")
    return 0.5 + sensitivity, 0.45 - 0.4 * sensitivity


SECONDS_PER_LETTER = 0.13  # a slow speaker: "Hey Jarvis" took 0.82 s for 9 letters, "Richie" 0.51 to 0.63 s for 6
KEYWORDS_DELAY_S = 0.5  # spotted 0.42 s after "Hey Jarvis" ends on the recording of tests/audio
TRAINED_DELAY_S = 0.35  # a trained model: from 0.16 s before its word ends to 0.33 s after (synthetic voices)


def span(spec: WakeSpec, delay_s: float) -> float:
    """How far before its detection a word may begin (`WakeWord.span_s`), the same in every Nestor SDK: the engine's
    delay after the word ends, plus `SECONDS_PER_LETTER` for each letter of the longest spelling (spaces and punctuation
    are not said). Rather long than short: the core takes off what was said before the word."""
    letters = max(sum(c.isalpha() for c in spelling) for spelling in (spec.word, *spec.variants))
    return delay_s + SECONDS_PER_LETTER * letters


def spell(word: str, tokens: Path) -> str:
    """`word` in the model's pieces (`tokens.txt`: a piece and its id a line): accents dropped, upper-cased, split into
    words at spaces and at punctuation other than an apostrophe ("Jean-Luc" is JEAN and LUC), each word marked as one
    and cut longest piece first, e.g. "hey jarvis" is `▁HE Y ▁JA R VI S` for the default model."""
    known = {line.split()[0] for line in tokens.read_text().splitlines() if line.strip()}
    plain = "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c)).upper()
    pieces: list[str] = []
    for part in "".join(c if c.isalnum() or c == "'" else " " for c in plain).split():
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


def keywords(spec: WakeSpec, tokens: Path) -> list[str]:
    """The lines of sherpa-onnx's keywords file for `spec`: one per distinct spelling, the word then each variant, each
    with the boost and threshold of its sensitivity and labelled with the word, e.g. `▁NE S TOR :1.000 #0.250 @Nestor`.
    A word it cannot spell raises; a variant it cannot spell is left out."""
    boost, threshold = tuning(spec.sensitivity)
    spellings = [spell(spec.word, tokens)]
    for variant in spec.variants:
        try:
            spelled = spell(variant, tokens)
        except ValueError as error:
            logger.warning("%s: variant left out", error)
            continue
        if spelled not in spellings:
            spellings.append(spelled)
    label = "_".join(spec.word.split())  # the file's syntax: no space in a label
    return [f"{spelled} :{boost:.3f} #{threshold:.3f} @{label}" for spelled in spellings]


class KeywordWakeWord(WakeWord):
    """A word and its variants spotted by sherpa-onnx. It tells no probability, only that every piece of a spelling
    cleared its threshold: that threshold is the score sent with the wake, a lower bound."""

    def __init__(self, spec: WakeSpec, folder: Path) -> None:
        """`folder`: a sherpa-onnx keyword spotting model (its encoder, decoder and joiner in ONNX, the int8 ones when
        there are both, and `tokens.txt`)."""
        self.word, self.span_s = spec.word, span(spec, KEYWORDS_DELAY_S)
        tokens = folder / "tokens.txt"
        if not tokens.is_file():
            raise ValueError(f"{folder} is not a keyword spotting model: no tokens.txt")
        _, self.threshold = tuning(spec.sensitivity)
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as listed:  # the spotter reads its words from a file
            listed.write("\n".join(keywords(spec, tokens)) + "\n")
            listed.flush()
            self._spotter = KeywordSpotter(tokens=str(tokens), encoder=_part(folder, "encoder"),
                                           decoder=_part(folder, "decoder"), joiner=_part(folder, "joiner"),
                                           keywords_file=listed.name, num_threads=1)  # fmt: skip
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
                found = Detection(self.word, round(self.threshold, 3))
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


class Keywords:
    """The keywords engine of `WakeEngines`: `KeywordWakeWord` on a sherpa-onnx model."""

    def __init__(self, folder: Path | None = None, *, cache: Path | None = None) -> None:
        """`folder`: a sherpa-onnx keyword spotting model; by default `KEYWORDS_MODEL`, downloaded into `cache` (by
        default the SDK's) the first time a word is spotted."""
        self._folder, self._cache = folder, cache

    def __call__(self, spec: WakeSpec) -> WakeWord:
        if self._folder is None:
            self._folder = keywords_model(self._cache)
        return KeywordWakeWord(spec, self._folder)


def threshold(sensitivity: float) -> float:
    """The score a trained model must reach for a `sensitivity` from 0 to 1: 0.9 - 0.8 s (0.9 to 0.1), 0.5 at the
    middle, where livekit-wakeword calibrates its models. Higher wakes more easily."""
    if not 0 <= sensitivity <= 1:
        raise ValueError("a sensitivity is from 0 to 1")
    return 0.9 - 0.8 * sensitivity


class TrainedWakeWord(WakeWord):
    """The household's word heard by the model trained for it (`spec.model`, format `LIVEKIT_FORMAT`): woken when its
    score reaches `threshold(spec.sensitivity)`, that score sent with the wake. A `WakeEngines` engine as it is."""

    def __init__(self, spec: WakeSpec) -> None:
        if spec.model is None or spec.model.format != LIVEKIT_FORMAT:
            raise ValueError(f"a trained wake word needs a {LIVEKIT_FORMAT} model")
        import onnxruntime  # here, as in `SileroVad`; livekit.wakeword imports it too
        from livekit.wakeword import WakeWordModel

        self.word, self.threshold, self.span_s = spec.word, threshold(spec.sensitivity), span(spec, TRAINED_DELAY_S)
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        model = WakeWordModel(sess_options=options)
        model.load_model(spec.model.path, "word")  # raises ValueError for a file that is not such a model
        self._model = model
        self._down = Resampler(DETECTION_RATE)

    def hear(self, pcm: bytes, sample_rate: int) -> Detection | None:
        score = self._model.predict(np.frombuffer(self._down(pcm, sample_rate), np.int16))["word"]
        if score < self.threshold:
            return None
        self._model.reset()  # heard once: the next wake needs the word said again
        return Detection(self.word, round(score, 3))

    def reset(self) -> None:
        self._model.reset()
        self._down = Resampler(DETECTION_RATE)


ENGINES = {LIVEKIT_FORMAT: TrainedWakeWord}  # the engine of each model format that ships, for `WakeEngines(models=)`


class SileroVad(VoiceActivity):
    """Each 32 ms step is speech when Silero's probability of speech for it reaches the threshold, as soon as it does
    and with no hysteresis: what a satellite does with it (`WakeGate`) keeps its own times."""

    def __init__(self, threshold: float = 0.5) -> None:
        """`threshold`: the probability of speech from which a step is speech, from 0 to 1."""
        import onnxruntime  # here: on a Hyper-V guest, its import writes a warning on stderr it cannot be told not to

        self._threshold = threshold
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = options.inter_op_num_threads = 1
        self._model = onnxruntime.InferenceSession(str(SILERO_MODEL), options, providers=["CPUExecutionProvider"])
        self._rate = np.array(DETECTION_RATE, np.int64)
        self._window = np.zeros((1, SILERO_CONTEXT + SILERO_STEP), np.float32)  # the context, then the step
        self._samples = self._window[0]
        self.reset()

    def speech(self, pcm: bytes, sample_rate: int) -> bool:
        heard = np.frombuffer(self._down(pcm, sample_rate), np.int16)
        while len(heard):
            taken = min(len(heard), len(self._samples) - self._filled)
            np.multiply(heard[:taken], FULL_SCALE, out=self._samples[self._filled : self._filled + taken])
            self._filled, heard = self._filled + taken, heard[taken:]
            if self._filled == len(self._samples):
                inputs = {"input": self._window, "state": self._state, "sr": self._rate}
                probability, self._state = cast("list[np.ndarray]", self._model.run(None, inputs))
                self._speech = bool(probability[0, 0] >= self._threshold)
                self._samples[:SILERO_CONTEXT] = self._samples[-SILERO_CONTEXT:]
                self._filled = SILERO_CONTEXT
        return self._speech

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), np.float32)
        self._down = Resampler(DETECTION_RATE)
        self._samples[:SILERO_CONTEXT] = 0
        self._filled = SILERO_CONTEXT
        self._speech = False
