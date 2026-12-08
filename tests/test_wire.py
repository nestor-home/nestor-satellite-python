from typing import Any

import pytest

from nestor_satellite import Capability, Device, Expression, Manifest, ProtocolError, WakeBy, WakeEngine, wire


def message(kind: str, payload: Any) -> dict[str, Any]:
    return {"type": kind, "id": "m-1", "at": "2026-10-30T12:00:00+00:00", "payload": payload}


def test_a_message_type_this_sdk_does_not_know_is_read_as_nothing() -> None:
    assert wire.parse(message("intent.dance", {"style": "tango"})) == wire.Received("m-1", None)


def test_identify_is_read_as_an_intent() -> None:
    assert wire.parse(message("intent.identify", {})).message == wire.IdentifyIntent()


def test_an_expression_without_intensity_is_at_full_intensity() -> None:
    received = wire.parse(message("intent.expression", {"expression": "joy"}))
    assert received.message == wire.ExpressionIntent(Expression.JOY, 1.0)


@pytest.mark.parametrize(
    "data",
    [
        ["not", "a", "message"],
        {"type": "intent.beat", "payload": {}},
        message("intent.beat", ["not", "an", "object"]),
        message("intent.behavior", {"behavior": "dancing"}),
        message("intent.expression", {"expression": "joy", "intensity": 3}),
        message("intent.expression", {"expression": "joy", "intensity": True}),
        message("welcome", {"room": "salon"}),
        message("intent.text", {"text": ""}),
        message("intent.text", {"text": "x" * 16001}),
        message("intent.text", {"text": "Bonjour.", "final": "yes"}),
        message("intent.media.open", {"session": "s-1", "video": True, "audio": False, "max_s": 0}),
        message("intent.media.open", {"session": "s-1", "video": "yes", "audio": False, "max_s": 60}),
        message("intent.media.open", {"session": "", "video": True, "audio": False, "max_s": 60}),
        message("intent.media.close", {}),
    ],
    ids=[
        "not an object",
        "no id",
        "payload not an object",
        "unknown behavior",
        "too intense",
        "boolean",
        "partial",
        "empty text",
        "text too long",
        "final not a boolean",
        "a session of no time",
        "video not a boolean",
        "no session id",
        "closing no session",
    ],
)
def test_a_malformed_message_from_the_core_is_a_protocol_error(data: Any) -> None:
    with pytest.raises(ProtocolError):
        wire.parse(data)


@pytest.mark.parametrize(("count", "confidence"), [(-1, 0.5), (True, 0.5), (1.5, 0.5), (1, 1.2), (1, "high")])
def test_an_invalid_observation_is_refused_before_it_is_sent(count: Any, confidence: Any) -> None:
    with pytest.raises(ProtocolError):
        wire.person_detected(count, confidence)


@pytest.mark.parametrize("text", ["", "x" * 4001, None])
def test_typed_text_out_of_bounds_is_refused_before_it_is_sent(text: Any) -> None:
    with pytest.raises(ProtocolError):
        wire.text_input(text)


@pytest.mark.parametrize(
    "build",
    [
        lambda: Device("Salon TV", "tv", "salon"),
        lambda: Device("tv", "tv", "salon:2"),
        lambda: Device("tv", "", "salon"),
        lambda: Capability("camera"),
        lambda: Capability("audio.capture", {"name": "other"}),
        lambda: Device("tv", "tv", "salon", brand="Pollen Robotics"),
        lambda: Manifest.of(Device("tv", "tv", "salon"), "audio.capture", "audio.capture"),
        lambda: Manifest(Device("tv", "tv", "salon"), pairing_methods=()),
    ],
    ids=[
        "id with spaces",
        "room with a colon",
        "no model",
        "no family",
        "name in params",
        "brand not a slug",
        "capability twice",
        "no pairing method",
    ],
)
def test_a_manifest_that_the_core_would_refuse_cannot_be_built(build: Any) -> None:
    with pytest.raises(ProtocolError):
        build()


def test_the_core_asks_to_listen() -> None:
    assert wire.parse(message("intent.listen", {})).message == wire.ListenIntent()


@pytest.mark.parametrize(
    "payload",
    [{"reason": "no_speech"}, {"reason": "bored"}, {}],
    ids=["a known reason", "a reason of a newer core", "no reason"],
)
def test_the_core_puts_it_to_sleep_whatever_the_reason(payload: dict[str, str]) -> None:
    assert wire.parse(message("intent.sleep", payload)).message == wire.SleepIntent()


@pytest.mark.parametrize(
    ("by", "word", "score"),
    [(WakeBy.MANUAL, "Hey Jarvis", 0.9), (WakeBy.WORD, None, None), (WakeBy.WORD, "Hey Jarvis", None),
     (WakeBy.WORD, "", 0.9), (WakeBy.WORD, "x" * 65, 0.9), (WakeBy.WORD, "Hey Jarvis", 1.2)],
    ids=["a word with a manual wake", "no word", "no score", "an empty word", "a word too long", "a score above 1"],
)  # fmt: skip
def test_a_wake_off_contract_is_refused_before_it_is_sent(by: WakeBy, word: Any, score: Any) -> None:
    with pytest.raises(ProtocolError):
        wire.wake(by, word, score)


DIGEST = "ab" * 32
MODEL = {"sha256": DIGEST, "size": 2_400_000, "format": "livekit-wakeword"}


def test_the_households_word_comes_with_the_welcome_and_when_it_changes() -> None:
    welcome = {"device_id": "d", "room": "salon", "capabilities": ["audio.capture"]}
    assert wire.parse(message("welcome", welcome)).message == wire.Welcome("d", "salon", frozenset({"audio.capture"}))
    given = wire.parse(message("welcome", welcome | {"wake": {"word": "Richie", "model": MODEL}})).message
    assert isinstance(given, wire.Welcome)
    assert given.wake == wire.WakeSetting("Richie", wire.WakeModel(DIGEST, 2_400_000))
    changed = wire.parse(message("intent.wake_word", {"word": "Nestor", "model": None})).message
    assert changed == wire.WakeWordIntent(wire.WakeSetting("Nestor"))


@pytest.mark.parametrize(
    "payload",
    [{"word": "", "model": None}, {"word": "x" * 65, "model": None}, {"word": "Richie"},
     {"word": "Richie", "model": MODEL | {"sha256": "AB" * 32}}, {"word": "Richie", "model": MODEL | {"size": 0}},
     {"word": "Richie", "model": MODEL | {"format": "microwakeword"}}],
    ids=["an empty word", "a word too long", "no model said", "a digest in capitals", "an empty model",
         "another format"],
)  # fmt: skip
def test_a_wake_word_off_contract_is_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(ProtocolError):
        wire.parse(message("intent.wake_word", payload))


def test_what_listens_is_said_with_why_the_model_could_not_be_used_cut_to_its_limit() -> None:
    sent = wire.wake_word("Richie", WakeEngine.KEYWORDS, "x" * 600)["payload"]
    assert (sent["engine"], len(sent["error"])) == ("keywords", wire.WAKE_ERROR_MAX)
    assert wire.wake_word("Richie", WakeEngine.MODEL)["payload"] == {"word": "Richie", "engine": "model", "error": None}
    with pytest.raises(ProtocolError):
        wire.wake_word("", WakeEngine.NONE)
