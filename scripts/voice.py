"""Record the clips the SDKs play to say a device code, and the sentences they say by themselves
(`src/nestor_satellite/voice/`), with Kokoro; and make the sounds of `speech.SOUNDS` (one for each meaning of
`intent.acknowledge`), synthesised here.

    uv run --with kokoro-onnx==0.6.1 python scripts/voice.py   # the clips and the sounds
    uv run python scripts/voice.py --sounds                    # the sounds only, the clips kept

For each language: the ten digits, each piece of text of the catalogue's `device-code-spoken`
around the digits, and each sentence of `speech.SENTENCES`. Run it again after changing them, then
copy `voice/` to the TypeScript and Rust SDKs. Same model, same voices, same machine: same clips.

Kokoro's weights are Apache-2.0 and its training data permissive (see `voice/LICENSE`). Piper was
measured first and set aside: its French voices are either unintelligible (fr_FR-mls) or derived
from data under research or non-commercial licences. `scripts/voice_bench.py` measures the clips.
"""

import argparse
import hashlib
import json
import shutil
import tempfile
import unicodedata
import urllib.request
import wave
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from av import AudioFrame, AudioResampler

from nestor_satellite.i18n import LANGUAGES, Messages
from nestor_satellite.speech import SENTENCES, SOUNDS, key, pieces

if TYPE_CHECKING:
    from kokoro_onnx import Kokoro

OUT = Path(__file__).parent.parent / "src" / "nestor_satellite" / "voice"
CACHE = Path.home() / ".cache" / "nestor-satellite-voice"
RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0"
MODEL = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
VOICES = {"en": ("af_heart", "en-us"), "fr": ("ff_siwis", "fr-fr")}
# How each digit is written for the voice, measured with voice_bench.py: a French digit alone
# reads best exclaimed, except seven ("sept !" is heard "six").
DIGITS = {"en": {}, "fr": {d: f"{d} !" for d in "012345689"}}
RATE = 16_000  # mono 16-bit: enough for speech, and every platform reads WAV
PAUSES_MS = {"after_text": 250, "between_digits": 350, "after_digits": 800}
SILENCE = 300  # below this (about -40 dBFS), the start and end of a clip are trimmed
MARGIN_S = 0.02
PEAK = 0.7  # every clip at the same loudness, whatever the voice


def model() -> dict[str, Path]:
    CACHE.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, digest in MODEL.items():
        path = paths[name] = CACHE / name
        if not path.exists():
            urllib.request.urlretrieve(f"{RELEASE}/{name}", path)
        found = hashlib.sha256(path.read_bytes()).hexdigest()
        if found != digest:
            raise SystemExit(f"{name}: sha256 {found}, expected {digest}")
    return paths


def say(kokoro: "Kokoro", lang: str, text: str) -> bytes:
    voice, language = VOICES[lang]
    samples, rate = kokoro.create(text, voice=voice, lang=language)
    audio = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    loud = np.flatnonzero(np.abs(audio) > SILENCE)
    margin = int(rate * MARGIN_S)
    audio = audio[max(loud[0] - margin, 0) : loud[-1] + margin]
    audio = (audio.astype(np.float64) * (PEAK * 32767 / np.abs(audio).max())).astype(np.int16)
    frame = AudioFrame(format="s16", layout="mono", samples=len(audio))
    frame.planes[0].update(audio.tobytes())
    frame.sample_rate = rate
    resampler = AudioResampler(format="s16", layout="mono", rate=RATE)
    return b"".join(
        bytes(f.planes[0])[: f.samples * 2] for f in [*resampler.resample(frame), *resampler.resample(None)]
    )


def write(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(RATE)
        clip.writeframes(pcm)


def bells(
    length_s: float, notes: tuple[tuple[float, float], ...], *, decay_s: float, attack_s: float, peak: float
) -> bytes:
    """Bell notes (`start` in seconds, `pitch` in Hz), each fading out, at `peak` of full scale."""
    time = np.arange(int(RATE * length_s)) / RATE
    sound = np.zeros_like(time)
    for start, pitch in notes:
        t = np.clip(time - start, 0, None)
        bell = np.sin(2 * np.pi * pitch * t) + 0.25 * np.sin(2 * np.pi * 2 * pitch * t)
        envelope = np.where(time >= start, np.exp(-t / decay_s) * np.minimum(t / attack_s, 1), 0)
        sound += bell * envelope
    return (sound * (peak * 32767 / np.abs(sound).max())).astype(np.int16).tobytes()


def heard() -> bytes:
    """One soft note (D5), gently attacked and quickly gone: the assistant is at work, quieter than the others."""
    return bells(0.16, ((0.0, 587.33),), decay_s=0.04, attack_s=0.015, peak=0.3)


def done() -> bytes:
    """Two soft bell notes going up a fifth (A5, then E6), each fading out: short, and never mistaken for speech."""
    return bells(0.22, ((0.0, 880.0), (0.07, 1318.5)), decay_s=0.045, attack_s=0.004, peak=0.5)


def failed() -> bytes:
    """Two low notes going down a major third (E4, then C4), fading slower: clearly not `done`, and still short."""
    return bells(0.3, ((0.0, 329.63), (0.1, 261.63)), decay_s=0.06, attack_s=0.004, peak=0.5)


SYNTHESISED = {"heard": heard, "done": done, "failed": failed}


def name(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return "-".join("".join(c if c.isalnum() else " " for c in ascii_text.lower()).split())


def record() -> dict[str, dict[str, str]]:
    """Every clip of every language, recorded again in an emptied `voice/`: the clips of each language by their text."""
    import espeakng_loader
    from kokoro_onnx import EspeakConfig, Kokoro

    paths = model()
    # espeak-ng ignores a data folder whose path is long (as in a virtual environment): give it a short one.
    with tempfile.TemporaryDirectory(prefix="esp") as short:
        data = Path(short) / "d"
        data.symlink_to(espeakng_loader.get_data_path())
        espeak = EspeakConfig(lib_path=espeakng_loader.get_library_path(), data_path=str(data))
        kokoro = Kokoro(str(paths["kokoro-v1.0.onnx"]), str(paths["voices-v1.0.bin"]), espeak_config=espeak)
        languages: dict[str, dict[str, str]] = {}
        shutil.rmtree(OUT, ignore_errors=True)
        for lang in LANGUAGES:
            texts = {str(d): DIGITS[lang].get(str(d), f"{d}.") for d in range(10)}
            texts |= {t: f"{t}." for t in map(key, pieces(Messages(lang))) if t}
            texts |= {key(Messages(lang)(sentence)): Messages(lang)(sentence) for sentence in SENTENCES}
            clips = {}
            (OUT / lang).mkdir(parents=True)
            for text, spoken in texts.items():
                clips[text] = f"{lang}/{name(text)}.wav"
                write(OUT / clips[text], say(kokoro, lang, spoken))
            languages[lang] = clips
    return languages


def main() -> None:
    parser = argparse.ArgumentParser(description="Record voice/ and make its sounds.")
    parser.add_argument("--sounds", action="store_true", help="make the sounds again, the clips kept")
    if parser.parse_args().sounds:
        kept = json.loads((OUT / "index.json").read_text("utf-8"))
        for path in kept["sounds"].values():
            (OUT / path).unlink(missing_ok=True)
        languages = kept["languages"]
    else:
        languages = record()
    sounds = {sound: f"{sound}.wav" for sound in SOUNDS}
    for sound, path in sounds.items():
        write(OUT / path, SYNTHESISED[sound]())
    index = {"sample_rate": RATE, "pauses_ms": PAUSES_MS, "languages": languages, "sounds": sounds}
    (OUT / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n", "utf-8")
    (OUT / "LICENSE").write_text(LICENSE, "utf-8")


LICENSE = """\
The clips in this folder say a satellite's pairing code, and that Nestor cannot be reached. They were
recorded by scripts/voice.py in nestor-satellite-python with Kokoro-82M v1.0
(https://huggingface.co/hexgrad/Kokoro-82M, Apache-2.0 weights, trained on permissive or
non-copyrighted audio), run by kokoro-onnx 0.6.1 (MIT):

- en: voice af_heart;
- fr: voice ff_siwis, trained on the SIWIS French Speech Synthesis Database
  (https://datashare.ed.ac.uk/handle/10283/2353), CC BY 4.0.

The clips are shared under the Creative Commons Attribution 4.0 International licence
(https://creativecommons.org/licenses/by/4.0/). Attribution: "Voice: Kokoro-82M (hexgrad),
French voice trained on the SIWIS French Speech Synthesis Database (Honnet et al., 2017)."

heard.wav, done.wav and failed.wav, the sounds played when Nestor acknowledges a turn (heard, a quick
action done, no answer), are synthesised by the same script (sine notes, no recording) and dedicated to
the public domain under CC0 1.0
(https://creativecommons.org/publicdomain/zero/1.0/).
"""


if __name__ == "__main__":
    main()
