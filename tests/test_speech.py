"""The SDK's own voice: a device with a speaker and no screen says its code from recorded clips."""

import asyncio
import json
import wave
from importlib.resources import files

import pytest

from nestor_satellite import Meaning, speech
from nestor_satellite.audio import AHEAD_S, RecordingSink
from nestor_satellite.i18n import LANGUAGES, Messages
from nestor_satellite.speech import Clip, Pause, RecordedVoice, announcement, key, pieces

VOICE = files("nestor_satellite").joinpath("voice")
INDEX = json.loads(VOICE.joinpath("index.json").read_text("utf-8"))


def clip(lang: str, text: str) -> bytes:
    with VOICE.joinpath(INDEX["languages"][lang][text]).open("rb") as file, wave.open(file) as recorded:
        return recorded.readframes(recorded.getnframes())


async def no_wait(_s: float) -> None:
    await asyncio.sleep(0)


def test_the_code_is_said_digit_by_digit_twice_after_the_catalogues_sentence() -> None:
    steps = announcement(Messages("en"), "042")
    digits = [Clip("0"), Pause(350), Clip("4"), Pause(350), Clip("2")]
    assert steps == [Clip("Pairing code"), Pause(250), *digits, Pause(800), Clip("I repeat"), Pause(250), *digits]


def test_in_french_it_says_the_french_sentence() -> None:
    texts = [step.text for step in announcement(Messages("fr"), "7") if isinstance(step, Clip)]
    assert texts == ["Code d'appairage", "7", "Je répète", "7"]


@pytest.mark.parametrize("lang", LANGUAGES)
def test_every_piece_of_every_sentence_and_every_digit_has_a_clip(lang: str) -> None:
    texts = {key(piece) for piece in pieces(Messages(lang))} - {""} | {str(d) for d in range(10)}
    texts |= {key(Messages(lang)(sentence)) for sentence in speech.SENTENCES}
    assert set(INDEX["languages"][lang]) == texts
    for text in texts:
        with VOICE.joinpath(INDEX["languages"][lang][text]).open("rb") as file, wave.open(file) as recorded:
            assert (recorded.getnchannels(), recorded.getsampwidth()) == (1, 2)
            assert recorded.getframerate() == INDEX["sample_rate"]


def test_the_clips_say_where_they_come_from_and_under_which_licence() -> None:
    text = VOICE.joinpath("LICENSE").read_text("utf-8")
    assert "Kokoro" in text and "CC BY 4.0" in text and "SIWIS" in text
    assert all(f"{sound}.wav" in text for sound in speech.SOUNDS) and "CC0" in text


def test_each_meaning_of_an_acknowledgement_has_its_own_short_sound_in_the_clips_format() -> None:
    assert set(INDEX["sounds"]) == set(speech.SOUNDS) == set(Meaning)
    for meaning in Meaning:
        with VOICE.joinpath(INDEX["sounds"][meaning]).open("rb") as file, wave.open(file) as recorded:
            assert (recorded.getnchannels(), recorded.getsampwidth(), recorded.getframerate()) == (1, 2, 16_000)
            assert speech.sound(meaning, 16_000) == recorded.readframes(recorded.getnframes())
        assert 0 < len(speech.sound(meaning, 16_000)) / 2 / 16_000 <= 0.3, "a cue, not a sentence"
    assert len({speech.sound(meaning, 16_000) for meaning in Meaning}) == len(Meaning), "each meaning heard apart"
    with pytest.raises(ValueError, match="no recorded sound"):
        speech.sound("core-unreachable-spoken", 16_000)


def test_a_language_without_clips_is_said_in_english(monkeypatch: pytest.MonkeyPatch) -> None:
    english_only = INDEX | {"languages": {"en": INDEX["languages"]["en"]}}
    monkeypatch.setattr(speech, "index", lambda: english_only)
    voice = RecordedVoice(RecordingSink(), Messages("fr"))
    assert voice.language == "en"
    assert RecordedVoice(RecordingSink(), Messages("de")).language == "en", "no catalogue either"


async def test_the_speaker_plays_the_clips_and_the_pauses_in_order() -> None:
    sink = RecordingSink(16_000)
    voice = RecordedVoice(sink, Messages("fr"), sleep=no_wait)
    voice.say_code("05")
    await voice.finished()

    def pause(ms: int) -> bytes:
        return bytes(16 * ms * 2)

    said = clip("fr", "0") + pause(350) + clip("fr", "5")
    expected = clip("fr", "Code d'appairage") + pause(250) + said + pause(800)
    expected += clip("fr", "Je répète") + pause(250) + said
    assert bytes(sink.played) == expected
    assert not voice.speaking


@pytest.mark.parametrize(("lang", "said"), [("en", "I can't reach Nestor right now"),
                                            ("fr", "Je n'arrive pas à joindre Nestor pour le moment")])  # fmt: skip
async def test_it_says_that_nestor_cannot_be_reached_in_the_devices_language(lang: str, said: str) -> None:
    sink = RecordingSink(16_000)
    voice = RecordedVoice(sink, Messages(lang), sleep=no_wait)
    voice.say("core-unreachable-spoken")
    await voice.finished()
    assert bytes(sink.played) == clip(lang, said)
    with pytest.raises(ValueError, match="no recorded clip"):
        voice.say("device-code-shown")


async def test_the_clips_are_played_at_the_speakers_rate() -> None:
    slow, fast = RecordingSink(16_000), RecordingSink(48_000)
    for sink in (slow, fast):
        voice = RecordedVoice(sink, Messages("en"), sleep=no_wait)
        voice.say_code("8")
        await voice.finished()
    assert len(fast.played) == pytest.approx(3 * len(slow.played), rel=0.01)


class Clocked(RecordingSink):
    """Notes how much audio it had been given when, to compare with real time."""

    def __init__(self) -> None:
        super().__init__(16_000)
        self.loop = asyncio.get_running_loop()
        self.started = self.loop.time()
        self.ahead: list[float] = []

    async def write(self, pcm: bytes) -> None:
        await super().write(pcm)
        self.ahead.append(len(self.played) / 2 / self.sample_rate - (self.loop.time() - self.started))


async def test_it_plays_in_real_time_and_stops_at_once() -> None:
    sink = Clocked()
    voice = RecordedVoice(sink, Messages("en"))
    voice.say_code("123456")
    await asyncio.sleep(0.4)
    voice.stop()
    played = len(sink.played)
    await asyncio.sleep(0.2)

    assert len(sink.played) == played, "nothing is played once stopped"
    assert played > 0, "it played meanwhile"
    assert max(sink.ahead) <= AHEAD_S + 0.03, "the speaker never holds more than a moment of audio"


async def test_a_new_code_replaces_the_one_being_said() -> None:
    sink = RecordingSink(16_000)
    voice = RecordedVoice(sink, Messages("en"))
    voice.say_code("111111")
    await asyncio.sleep(0.2)
    voice.say_code("222222")
    voice.stop()
    await voice.finished()
    assert not voice.speaking
