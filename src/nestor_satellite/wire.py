"""Messages on the link, one WebSocket text frame each: a JSON envelope `{"type", "id", "at", "payload"}`.

The satellite sends `hello` first (its manifest and token), then `ack`s, observations (`observation.wake`,
`observation.wake.cancelled`, `observation.wake_word` and `observation.tool.result` included), typed text,
`update.status` and `media.snapshot`; the core sends `welcome` (with the household's wake word and the ICE servers that
reach it) and `intent.*` (`intent.media.*`, `intent.listen`, `intent.sleep`, `intent.wake_word`, `intent.ice`,
`intent.tool.call`, `intent.acknowledge` and `intent.attention` included). A message type this SDK does not know is
ignored, so a newer core does not break an older driver; a known type with an invalid payload is a `ProtocolError`.
"""

import base64
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from nestor_satellite.protocol import (
    Attention,
    Behavior,
    Expression,
    Manifest,
    Meaning,
    ProtocolError,
    UpdateState,
    WakeBy,
    WakeEngine,
)

TYPED_MAX = 4000  # characters a person types in one go (`input.text`)
SHOWN_MAX = 16000  # characters of one message of the assistant (`intent.text`)
SESSION_MAX = 64  # characters of a media session's id
LASTING_MAX_S = 3600  # the longest a media session may last
WORD_MAX = 64  # characters of a wake word
SNAPSHOT_MAX = 4_000_000  # characters of a still picture in base64 (`media.snapshot`): about 3 MB of JPEG
NOTES_MAX = 512  # characters of the address of an update's notes
WAKE_ERROR_MAX = 500  # characters of why the household's wake word model could not be used
VARIANTS_MAX = 10  # other spellings of the household's wake word
CALL_ID_MAX = 64  # characters of a tool call's id
OUTPUT_MAX = 8000  # characters of what a tool gives the model
TOOL_ERROR_MAX = 500  # characters of why a tool failed
ICE_SERVERS_MAX = 4  # ICE servers the core gives at once
ICE_URLS_MAX = 8  # addresses of one ICE server
ICE_TEXT_MAX = 512  # characters of an ICE server's address, username or credential
_ICE_URL = re.compile(r"(stun|stuns|turn|turns):\S+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_FORMAT = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def envelope(message_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {"type": message_type, "id": uuid.uuid4().hex, "at": datetime.now(UTC).isoformat(), "payload": payload}


def hello(manifest: Manifest, token: str) -> dict[str, Any]:
    return envelope("hello", {"manifest": manifest.to_json(), "token": token})


def ack(intent_id: str) -> dict[str, Any]:
    return envelope("ack", {"of": intent_id})


def person_detected(count: int, confidence: float) -> dict[str, Any]:
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ProtocolError(f"a person count is a non-negative integer, not {count!r}")
    return envelope("observation.person.detected", {"count": count, "confidence": _unit(confidence)})


def speech_activity(active: bool) -> dict[str, Any]:
    return envelope("observation.speech.activity", {"active": bool(active)})


def wake(by: WakeBy, word: str | None = None, score: float | None = None) -> dict[str, Any]:
    """The device woke (W2, W3, W5): by its `word`, heard with `score`; by a manual action or the core's
    `intent.listen`, with neither."""
    if (by is WakeBy.WORD) != (word is not None and score is not None):
        raise ProtocolError("a word and its score go with a wake by word, and only with it")
    if word is None or score is None:
        return envelope("observation.wake", {"by": by.value})
    if not 0 < len(word) <= WORD_MAX:
        raise ProtocolError(f"a wake word holds 1 to {WORD_MAX} characters")
    return envelope("observation.wake", {"by": by.value, "word": word, "score": _unit(score)})


def wake_cancelled() -> dict[str, Any]:
    """A person cut the device off while it was awake (W4)."""
    return envelope("observation.wake.cancelled", {})


def wake_word(word: str, engine: WakeEngine, error: str | None = None) -> dict[str, Any]:
    """What listens for the household's `word` now (W7), and why its model could not be used, if it could not: in
    English, cut to `WAKE_ERROR_MAX` characters, absent when there is none."""
    if not 0 < len(word) <= WORD_MAX:
        raise ProtocolError(f"a wake word holds 1 to {WORD_MAX} characters")
    if error is not None:
        error = error.strip()[:WAKE_ERROR_MAX] or None
    payload = {"word": word, "engine": engine.value} | ({"error": error} if error is not None else {})
    return envelope("observation.wake_word", payload)


def tool_result(call_id: str, *, output: str | None = None, error: str | None = None) -> dict[str, Any]:
    """What the tool call `call_id` gave: its `output` for the model, cut to `OUTPUT_MAX` characters, or why it failed
    (`error`, in English, cut to `TOOL_ERROR_MAX`). Exactly one of them."""
    if not 0 < len(call_id) <= CALL_ID_MAX:
        raise ProtocolError(f"a tool call's id holds 1 to {CALL_ID_MAX} characters")
    if (output is None) == (error is None):
        raise ProtocolError("a tool result holds its output or its error, one of them")
    if error is not None:
        payload = {"call_id": call_id, "error": error.strip()[:TOOL_ERROR_MAX] or "the tool failed"}
    else:
        payload = {"call_id": call_id, "output": (output or "")[:OUTPUT_MAX]}
    return envelope("observation.tool.result", payload)


def notes_link(url: object) -> bool:
    """Whether `url` can be the notes of `update.status`: an https address, no space, at most `NOTES_MAX`."""
    return isinstance(url, str) and url.startswith("https://") and 9 <= len(url) <= NOTES_MAX and " " not in url


def text_input(text: str) -> dict[str, Any]:
    if not isinstance(text, str) or not 0 < len(text) <= TYPED_MAX:
        raise ProtocolError(f"typed text holds 1 to {TYPED_MAX} characters")
    return envelope("input.text", {"text": text})


def update_status(state: UpdateState, version: str | None = None, notes: str | None = None) -> dict[str, Any]:
    """`notes`: an https address of what `version` changes, for people (the core only shows it)."""
    if (version is None) != (state is UpdateState.CURRENT) or (notes is not None and version is None):
        raise ProtocolError("a version, and its notes, go with every update state but current, and only with them")
    if notes is not None and not notes_link(notes):
        raise ProtocolError(f"notes are an https address of at most {NOTES_MAX} characters")
    payload = {"state": state.value} | ({"version": version} if version else {}) | ({"notes": notes} if notes else {})
    return envelope("update.status", payload)


def snapshot(of: str, jpeg: bytes) -> dict[str, Any]:
    """The still picture asked by the intent `of` (`media.snapshot`)."""
    encoded = base64.b64encode(jpeg).decode()
    if not 0 < len(encoded) <= SNAPSHOT_MAX:
        raise ProtocolError(f"a still picture holds 1 to {SNAPSHOT_MAX} characters in base64")
    return envelope("media.snapshot", {"of": of, "jpeg": encoded})


@dataclass(frozen=True, slots=True)
class WakeModel:
    """A model trained for the household's word, fetched from the core and checked by its digest. `format` names
    what can run it (e.g. `livekit-v2`): a device uses it only with an engine for that format."""

    format: str
    sha256: str
    size: int  # bytes


@dataclass(frozen=True, slots=True)
class WakeSetting:
    """The household's wake word (`welcome.wake`, `intent.wake_word`): its other spellings, how easily it wakes (0 to
    1, higher wakes more easily) and the model trained for it, if any."""

    word: str
    variants: tuple[str, ...] = ()
    sensitivity: float = 0.5
    model: WakeModel | None = None


@dataclass(frozen=True, slots=True)
class IceServer:
    """A STUN or TURN server that reaches the core (W3C `RTCIceServer`): a TURN server comes with the `username` and
    `credential` the core made for this device, a STUN server without."""

    urls: tuple[str, ...]
    username: str | None = None
    credential: str | None = None


@dataclass(frozen=True, slots=True)
class Welcome:
    device_id: str
    room: str
    capabilities: frozenset[str]  # what the household allowed, among what was declared
    voice: bool = True  # the core talks with it: its audio offers a voice (A1); else audio serves calls only
    wake: WakeSetting | None = None  # given when the device may capture audio
    ice: tuple[IceServer, ...] = ()  # how WebRTC reaches the core (R1); none: directly


@dataclass(frozen=True, slots=True)
class BehaviorIntent:
    behavior: Behavior


@dataclass(frozen=True, slots=True)
class ExpressionIntent:
    expression: Expression
    intensity: float = 1.0


@dataclass(frozen=True, slots=True)
class BeatIntent:
    pass


@dataclass(frozen=True, slots=True)
class IdentifyIntent:
    pass


@dataclass(frozen=True, slots=True)
class TextIntent:
    text: str
    final: bool = True  # the last message of the assistant's turn


@dataclass(frozen=True, slots=True)
class ListenIntent:
    """Listen for the answer to what the core just said aloud (W5)."""


@dataclass(frozen=True, slots=True)
class SleepIntent:
    """Back to sleep (W4), whatever the reason the core gives (`ended`, `no_speech`, `done`): the device has nothing to
    do with it."""


type WakeIntent = ListenIntent | SleepIntent


@dataclass(frozen=True, slots=True)
class WakeWordIntent:
    """The household's wake word, or its model, changed (W7)."""

    setting: WakeSetting


@dataclass(frozen=True, slots=True)
class IceIntent:
    """The ICE servers to reach the core with from now on (R1): fresh credentials, or other servers."""

    servers: tuple[IceServer, ...]


@dataclass(frozen=True, slots=True)
class UpdateIntent:
    version: str  # a person asks for it: installed only if it is the newer version the device found


@dataclass(frozen=True, slots=True)
class MediaOpenIntent:
    """A person opened a session: connect at once, with the camera's video when `video`, the microphone and the
    speaker both ways when `audio` (a call), for `max_s` seconds at most."""

    session: str
    video: bool
    audio: bool
    max_s: int


@dataclass(frozen=True, slots=True)
class MediaCloseIntent:
    session: str


@dataclass(frozen=True, slots=True)
class SnapshotIntent:
    """Take a still picture now and send it (`media.snapshot`, of this intent's id)."""


@dataclass(frozen=True, slots=True)
class ToolCallIntent:
    """Run the tool `name` with the `arguments` the model gave; answer with `observation.tool.result` of `call_id`."""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AcknowledgeIntent:
    """Show what `meaning` says of the turn, briefly and never with speech: `heard`, the assistant is at work on it (a
    thinking cue; again when its first words are slow); `done`, a quick action was done and nothing is said of it (a
    nod, a chime); `failed`, the assistant could not answer (a low tone, a shake of the head)."""

    meaning: Meaning


@dataclass(frozen=True, slots=True)
class AttentionIntent:
    """How far the device turns to the person, awake: the core sends `conversation` when the exchange goes on."""

    attention: Attention


type MediaIntent = MediaOpenIntent | MediaCloseIntent | SnapshotIntent
type Intent = (
    BehaviorIntent
    | ExpressionIntent
    | BeatIntent
    | IdentifyIntent
    | TextIntent
    | UpdateIntent
    | MediaIntent
    | WakeIntent
    | WakeWordIntent
    | IceIntent
    | ToolCallIntent
    | AcknowledgeIntent
    | AttentionIntent
)


@dataclass(frozen=True, slots=True)
class Received:
    id: str
    message: Welcome | Intent | None  # None: a message type this SDK does not know


def parse(data: Any) -> Received:
    """Read a message from the core."""
    if not isinstance(data, dict) or not {"type", "id", "payload"} <= data.keys():
        raise ProtocolError(f"not a Nestor message: {data!r}")
    kind, payload = data["type"], data["payload"]
    if not isinstance(payload, dict) or not isinstance(data["id"], str):
        raise ProtocolError(f"malformed {kind} message")
    try:
        match kind:
            case "welcome":
                voice = payload.get("voice", True)
                if not isinstance(voice, bool):
                    raise ValueError("expected a boolean voice")
                capabilities = frozenset(payload["capabilities"])
                wake = _wake(payload["wake"]) if "wake" in payload else None  # absent when not given, never null
                ice = _ice(payload["ice"]) if "ice" in payload else ()
                message = Welcome(str(payload["device_id"]), str(payload["room"]), capabilities, voice, wake, ice)
            case "intent.behavior":
                message = BehaviorIntent(Behavior(payload["behavior"]))
            case "intent.expression":
                intensity = _unit(payload.get("intensity", 1.0))
                message = ExpressionIntent(Expression(payload["expression"]), intensity)
            case "intent.beat":
                message = BeatIntent()
            case "intent.identify":
                message = IdentifyIntent()
            case "intent.text":
                text, final = payload["text"], payload.get("final", True)
                if not isinstance(text, str) or not 0 < len(text) <= SHOWN_MAX or not isinstance(final, bool):
                    raise ValueError(f"expected 1 to {SHOWN_MAX} characters and a boolean final")
                message = TextIntent(text, final)
            case "intent.update":
                if not isinstance(payload["version"], str) or not 0 < len(payload["version"]) <= 64:
                    raise ValueError("expected a version of 1 to 64 characters")
                message = UpdateIntent(payload["version"])
            case "intent.media.open":
                video, audio, max_s = payload["video"], payload["audio"], payload["max_s"]
                if not isinstance(video, bool) or not isinstance(audio, bool):
                    raise ValueError("expected booleans video and audio")
                if isinstance(max_s, bool) or not isinstance(max_s, int) or not 0 < max_s <= LASTING_MAX_S:
                    raise ValueError(f"expected max_s, an integer from 1 to {LASTING_MAX_S}")
                message = MediaOpenIntent(_session(payload["session"]), video, audio, max_s)
            case "intent.media.close":
                message = MediaCloseIntent(_session(payload["session"]))
            case "intent.media.snapshot":
                message = SnapshotIntent()
            case "intent.listen":
                message = ListenIntent()
            case "intent.sleep":
                message = SleepIntent()
            case "intent.wake_word":
                message = WakeWordIntent(_wake(payload))
            case "intent.ice":
                message = IceIntent(_ice(payload["servers"]))
            case "intent.tool.call":
                call_id, name, arguments = payload["call_id"], payload["name"], payload["arguments"]
                if not isinstance(call_id, str) or not 0 < len(call_id) <= CALL_ID_MAX:
                    raise ValueError(f"expected a call id of 1 to {CALL_ID_MAX} characters")
                if not isinstance(name, str) or not isinstance(arguments, dict):
                    raise ValueError("expected a tool's name and its arguments, an object")
                message = ToolCallIntent(call_id, name, arguments)
            case "intent.acknowledge":
                message = AcknowledgeIntent(Meaning(payload["meaning"]))
            case "intent.attention":
                message = AttentionIntent(Attention(payload["attention"]))
            case _:
                message = None
    except (KeyError, TypeError, ValueError) as error:
        raise ProtocolError(f"invalid {kind} payload {payload!r}: {error}") from None
    return Received(data["id"], message)


def _wake(value: Any) -> WakeSetting:
    word, variants, sensitivity = value["word"], value["variants"], value["sensitivity"]
    if not _word(word):
        raise ValueError(f"expected a wake word of 1 to {WORD_MAX} characters")
    if not isinstance(variants, list) or len(variants) > VARIANTS_MAX or not all(_word(v) for v in variants):
        raise ValueError(f"expected at most {VARIANTS_MAX} variants of 1 to {WORD_MAX} characters")
    if len(set(variants)) != len(variants):
        raise ValueError("expected distinct variants")
    if isinstance(sensitivity, bool) or not isinstance(sensitivity, int | float) or not 0 <= sensitivity <= 1:
        raise ValueError("expected a sensitivity from 0 to 1")
    if "model" not in value:  # absent when there is none, never null
        return WakeSetting(word, tuple(variants), float(sensitivity))
    model = value["model"]
    if not isinstance(model, dict):
        raise ValueError("expected a model, an object")
    model_format, sha256, size = model["format"], model["sha256"], model["size"]
    if not isinstance(model_format, str) or not _FORMAT.fullmatch(model_format):
        raise ValueError("expected a model's format: lowercase letters, digits, dots, dashes, underscores")
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise ValueError("expected a model's sha256 in 64 lowercase hexadecimal digits")
    if isinstance(size, bool) or not isinstance(size, int) or size < 1:
        raise ValueError("expected a model's size, a positive integer")
    return WakeSetting(word, tuple(variants), float(sensitivity), WakeModel(model_format, sha256, size))


def _ice(value: Any) -> tuple[IceServer, ...]:
    if not isinstance(value, list):
        raise ValueError("expected a list of ICE servers")
    if len(value) > ICE_SERVERS_MAX:
        raise ValueError(f"expected at most {ICE_SERVERS_MAX} ICE servers")
    return tuple(_ice_server(server) for server in value)


def _ice_server(value: Any) -> IceServer:
    urls = value["urls"]
    if not isinstance(urls, list) or not 0 < len(urls) <= ICE_URLS_MAX:
        raise ValueError(f"expected 1 to {ICE_URLS_MAX} addresses of an ICE server")
    if not all(_ice_text(url) and _ICE_URL.fullmatch(url) for url in urls):
        raise ValueError("expected stun:, stuns:, turn: or turns: addresses")
    given = {"username", "credential"} & value.keys()  # absent and never null
    if any(url.startswith(("turn:", "turns:")) for url in urls):
        if not (_ice_text(value.get("username")) and _ice_text(value.get("credential"))):
            raise ValueError("expected a username and a credential with a TURN server")
    elif given:
        raise ValueError("expected no username nor credential with a STUN server")
    return IceServer(tuple(urls), value.get("username"), value.get("credential"))


def _ice_text(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= ICE_TEXT_MAX


def _word(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= WORD_MAX


def _session(value: Any) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= SESSION_MAX:
        raise ValueError(f"expected a session id of 1 to {SESSION_MAX} characters")
    return value


def _unit(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise ProtocolError(f"expected a number between 0 and 1, not {value!r}")
    return float(value)
