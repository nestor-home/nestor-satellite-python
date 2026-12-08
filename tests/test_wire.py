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
MODEL = {"format": "livekit-v2", "sha256": DIGEST, "size": 2_400_000}
WORD = {"word": "Richie", "variants": ["Ritchie"], "sensitivity": 0.7}  # no model: absent


def test_the_households_word_comes_with_the_welcome_and_when_it_changes() -> None:
    welcome = {"device_id": "d", "room": "salon", "capabilities": ["audio.capture"]}
    assert wire.parse(message("welcome", welcome)).message == wire.Welcome("d", "salon", frozenset({"audio.capture"}))
    given = wire.parse(message("welcome", welcome | {"wake": WORD | {"model": MODEL}})).message
    assert isinstance(given, wire.Welcome)
    expected = wire.WakeSetting("Richie", ("Ritchie",), 0.7, wire.WakeModel("livekit-v2", DIGEST, 2_400_000))
    assert given.wake == expected
    changed = wire.parse(message("intent.wake_word", WORD | {"variants": [], "sensitivity": 0})).message
    assert changed == wire.WakeWordIntent(wire.WakeSetting("Richie", (), 0.0))


def test_a_welcome_with_a_null_wake_is_refused() -> None:
    welcome = {"device_id": "d", "room": "salon", "capabilities": ["audio.capture"], "wake": None}
    with pytest.raises(ProtocolError):
        wire.parse(message("welcome", welcome))


@pytest.mark.parametrize(
    "payload",
    [WORD | {"word": ""}, WORD | {"word": "x" * 65}, {"word": "Richie"}, WORD | {"model": None},
     WORD | {"variants": ["Ritchie", "Ritchie"]}, WORD | {"variants": [f"R{i}" for i in range(11)]},
     WORD | {"variants": [""]}, WORD | {"sensitivity": 1.2}, WORD | {"sensitivity": True},
     WORD | {"model": MODEL | {"sha256": "AB" * 32}}, WORD | {"model": MODEL | {"size": 0}},
     WORD | {"model": MODEL | {"format": "Not A Format"}}, WORD | {"model": MODEL | {"format": "x" * 65}}],
    ids=["an empty word", "a word too long", "no variants nor sensitivity said", "a model said as null",
         "a variant twice", "too many variants", "an empty variant", "a sensitivity above 1",
         "a sensitivity that is a boolean", "a digest in capitals",
         "an empty model", "a format with spaces and capitals", "a format too long"],
)  # fmt: skip
def test_a_wake_word_off_contract_is_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(ProtocolError):
        wire.parse(message("intent.wake_word", payload))


def test_what_listens_is_said_with_why_the_model_could_not_be_used_cut_to_its_limit() -> None:
    sent = wire.wake_word("Richie", WakeEngine.KEYWORDS, "x" * 600)["payload"]
    assert (sent["engine"], len(sent["error"])) == ("keywords", wire.WAKE_ERROR_MAX)
    assert wire.wake_word("Richie", WakeEngine.MODEL)["payload"] == {"word": "Richie", "engine": "model"}, (
        "no error: absent"
    )
    with pytest.raises(ProtocolError):
        wire.wake_word("", WakeEngine.NONE)
