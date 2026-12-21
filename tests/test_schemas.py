"""What the SDK sends, against its copy of the protocol schemas, and what the server reads of it, and back."""

import json
from importlib.resources import files
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from nestor.modules.behavior import Behavior as ServerBehavior
from nestor.modules.behavior import Expression as ServerExpression
from nestor.modules.satellites import Meaning as ServerMeaning
from nestor.modules.satellites import SleepReason
from nestor.modules.satellites import wire as server
from referencing import Registry, Resource

from nestor_satellite import (
    AUDIO_CAPTURE,
    PERSON_DETECTION,
    TOOLS,
    Attention,
    Behavior,
    Capability,
    Device,
    Expression,
    Manifest,
    Meaning,
    PairingMethod,
    ProtocolError,
    Risk,
    ToolSpec,
    UpdateState,
    WakeBy,
    WakeEngine,
    wire,
)

COPY = {p.name: json.loads(p.read_text()) for p in files("nestor_satellite").joinpath("schemas").iterdir()
        if p.name.endswith(".json")}  # fmt: skip
MANIFEST = Manifest(
    Device("enceinte-salon", "raspberry-pi-4", "salon", brand="raspberry"),
    (Capability(AUDIO_CAPTURE, {"formats": ["opus/48000"]}), Capability(PERSON_DETECTION, {"rate_hz": 10})),
    (PairingMethod.SPEECH, PairingMethod.PROVISIONING),
)


def _received(sent: server.Message) -> wire.Received:
    return wire.parse(json.loads(json.dumps(server.encode(sent, id="m-1"))))


def test_the_sdk_reads_every_behavior_and_expression_the_server_may_send() -> None:
    for behavior in ServerBehavior:
        expected = wire.BehaviorIntent(Behavior(behavior.value))
        assert _received(server.BehaviorIntent(behavior=behavior)) == wire.Received("m-1", expected)
    for expression in ServerExpression:
        expected = wire.ExpressionIntent(Expression(expression.value), 0.5)
        sent = server.ExpressionIntent(expression=expression, intensity=0.5)
        assert _received(sent) == wire.Received("m-1", expected)


def test_the_server_reads_every_pairing_method_the_sdk_declares() -> None:
    manifest = Manifest(MANIFEST.device, MANIFEST.capabilities, tuple(PairingMethod))
    assert server.Manifest.from_json(manifest.to_json()).to_json() == manifest.to_json()
    for method in (m for m in PairingMethod if m.enrollment):
        proof = server.EnrollmentProof.from_json({"enrollment_code": "ABCD2345", "method": method.value})
        assert proof.method.value == method.value


def _validator(name: str) -> Any:
    registry = Registry().with_resources((s["$id"], Resource.from_contents(s)) for s in COPY.values())
    return Draft202012Validator(COPY[name], registry=registry)


@pytest.mark.parametrize(
    "message",
    [
        wire.hello(MANIFEST, "nst1_token"),
        wire.ack("intent-1"),
        wire.person_detected(2, 0.75),
        wire.speech_activity(True),
        wire.text_input("Allume la lumière"),
        wire.text_input("x" * wire.TYPED_MAX),
        wire.update_status(UpdateState.CURRENT),
        wire.update_status(UpdateState.AVAILABLE, "0.6.0"),
        wire.snapshot("intent-1", b"\xff\xd8 a picture \xff\xd9"),
        wire.wake(WakeBy.WORD, "Hey Jarvis", 0.98),
        wire.wake(WakeBy.MANUAL),
        wire.wake(WakeBy.LISTEN),
        wire.wake_cancelled(),
    ],
    ids=lambda m: m["type"] + (f" by {m['payload']['by']}" if m["type"] == "observation.wake" else ""),
)
def test_what_the_sdk_sends_follows_the_schema_and_the_server_reads_it(message: dict[str, Any]) -> None:
    _validator(f"{message['type']}.json").validate(message)
    assert server.decode(json.loads(json.dumps(message))).message.message_type == message["type"]


@pytest.mark.parametrize(
    "message",
    [wire.wake_word("Richie", WakeEngine.KEYWORDS), wire.wake_word("Richie", WakeEngine.KEYWORDS, "a 404"),
     wire.wake_word("Richie", WakeEngine.MODEL), wire.wake_word("Richie", WakeEngine.NONE)],
    ids=["keywords", "keywords, the model failing", "model", "none"],
)  # fmt: skip
def test_what_listens_for_the_households_word_follows_the_schema(message: dict[str, Any]) -> None:
    """The published server does not read `observation.wake_word` yet: its schema is the core's of the next release."""
    _validator("observation.wake_word.json").validate(message)


@pytest.mark.parametrize(
    "message",
    [wire.tool_result("c-1", output="looking left"), wire.tool_result("c-1", output="x" * (wire.OUTPUT_MAX + 1)),
     wire.tool_result("c" * wire.CALL_ID_MAX, error="the motors are off"),
     wire.tool_result("c-1", error="x" * (wire.TOOL_ERROR_MAX + 1)),
     wire.hello(Manifest(MANIFEST.device, (Capability(TOOLS),), tools=tuple(
         ToolSpec(f"tool_{i}", "d" * 500, {"type": "object", "properties": {}}, Risk.WRITE) for i in range(20))),
         "nst1_token")],
    ids=["an output", "an output cut to its limit", "an error", "an error cut to its limit", "a manifest with tools"],
)  # fmt: skip
def test_what_the_sdk_says_of_its_tools_follows_the_schema(message: dict[str, Any]) -> None:
    """The published server does not read tools yet: their schemas are the core's of the next release."""
    _validator(f"{message['type']}.json").validate(message)


def test_a_tool_result_holds_its_output_or_its_error() -> None:
    for wrong in ({}, {"output": "ok", "error": "no"}):
        with pytest.raises(ProtocolError):
            wire.tool_result("c-1", **wrong)
    with pytest.raises(ProtocolError):
        wire.tool_result("", output="ok")


TURN = {
    "urls": ["turn:turn.example.org:3478?transport=udp", "turns:turn.example.org:5349?transport=tcp"],
    "username": "1765400000:enceinte-salon",
    "credential": "c2VjcmV0",
}
STUN = {"urls": ["stun:turn.example.org:3478"]}
SERVERS = (wire.IceServer(tuple(TURN["urls"]), TURN["username"], TURN["credential"]),
           wire.IceServer(tuple(STUN["urls"])))  # fmt: skip


@pytest.mark.parametrize(
    ("message_type", "payload", "expected"),
    [("intent.tool.call", {"call_id": "c-1", "name": "look_toward", "arguments": {"direction": "left"}},
      wire.ToolCallIntent("c-1", "look_toward", {"direction": "left"})),
     ("intent.acknowledge", {"meaning": "failed"}, wire.AcknowledgeIntent(Meaning.FAILED)),
     ("intent.sleep", {"reason": "ended"}, wire.SleepIntent()),
     ("intent.sleep", {"reason": "no_speech"}, wire.SleepIntent()),
     ("intent.sleep", {"reason": "done"}, wire.SleepIntent()),
     ("intent.attention", {"attention": "glance"}, wire.AttentionIntent(Attention.GLANCE)),
     ("intent.attention", {"attention": "conversation"}, wire.AttentionIntent(Attention.CONVERSATION)),
     ("welcome", {"device_id": "d", "room": "salon", "capabilities": ["audio.capture"],
                  "wake": {"word": "Richie", "variants": ["Ritchie"], "sensitivity": 0.6,
                           "model": {"format": "livekit-v2", "sha256": "0f" * 32, "size": 7}}},
      wire.Welcome("d", "salon", frozenset({"audio.capture"}),
                   wake=wire.WakeSetting("Richie", ("Ritchie",), 0.6, wire.WakeModel("livekit-v2", "0f" * 32, 7)))),
     ("intent.wake_word", {"word": "Nestor", "variants": [], "sensitivity": 0.5},
      wire.WakeWordIntent(wire.WakeSetting("Nestor"))),
     ("welcome", {"device_id": "d", "room": "salon", "capabilities": [], "ice": [TURN, STUN]},
      wire.Welcome("d", "salon", frozenset(), ice=SERVERS)),
     ("intent.ice", {"servers": [TURN, STUN]}, wire.IceIntent(SERVERS)),
     ("intent.ice", {"servers": []}, wire.IceIntent(()))],
    ids=["a tool call", "an acknowledgement", "sleep, ended", "sleep, no speech", "sleep, done",
         "a glance", "a conversation", "welcome with the household's word",
         "a new word", "welcome with its ICE servers", "new ICE servers", "no ICE servers any more"],
)  # fmt: skip
def test_the_sdk_reads_intents_and_the_welcome_as_the_schema_gives_them(
    message_type: str, payload: dict[str, Any], expected: object
) -> None:
    data = {"type": message_type, "id": "m-1", "at": "2026-12-09T12:00:00+00:00", "payload": payload}
    _validator(f"{message_type}.json").validate(data)
    assert wire.parse(data) == wire.Received("m-1", expected)  # ty: ignore[invalid-argument-type]


def test_an_acknowledgement_or_an_attention_without_a_known_value_is_refused() -> None:
    for kind, payload in (("intent.acknowledge", {}), ("intent.acknowledge", {"meaning": "maybe"}),
                          ("intent.attention", {}), ("intent.attention", {"attention": "stare"})):  # fmt: skip
        with pytest.raises(ProtocolError):
            wire.parse({"type": kind, "id": "m-1", "payload": payload})


def test_a_tool_call_off_contract_is_refused() -> None:
    for payload in ({"call_id": "", "name": "nod", "arguments": {}}, {"call_id": "c", "name": "nod", "arguments": []}):
        with pytest.raises(ProtocolError):
            wire.parse({"type": "intent.tool.call", "id": "m-1", "payload": payload})


@pytest.mark.parametrize(
    "servers",
    [[{"urls": []}], [{"urls": ["http://turn.example.org"]}], [{"urls": ["turn:t"] * 9}],
     [{"urls": ["turn:t"], "username": "u"}], [{"urls": ["turn:t"], "credential": "c"}],
     [{"urls": ["turn:t"], "username": 1, "credential": "c"}], ["stun:t"], [STUN] * 5, [{"urls": ["stun:"]}],
     [{"urls": ["turn:t t"]}], [{"urls": ["turn:" + "t" * 508]}],
     [{"urls": ["turn:t"], "username": "", "credential": ""}],
     [{"urls": ["turn:t"], "username": None, "credential": None}], [{"urls": ["turn:t"]}],
     [{"urls": ["stun:t", "turns:t?transport=tcp"]}], [{"urls": ["stun:t"], "username": "u", "credential": "c"}]],
    ids=["no address", "not stun or turn", "too many addresses", "a username alone", "a credential alone",
         "a username not a string", "an address, not a server", "too many servers", "no host", "a space",
         "an address too long", "empty credentials", "null credentials", "a TURN server without credentials",
         "a TURN address without credentials", "a STUN server with credentials"],
)  # fmt: skip
def test_ice_servers_off_contract_are_refused_as_the_schema_refuses_them(servers: list[dict[str, Any]]) -> None:
    data = {"type": "intent.ice", "id": "m-1", "at": "2026-12-10T12:00:00+00:00", "payload": {"servers": servers}}
    assert not _validator("intent.ice.json").is_valid(data)
    with pytest.raises(ProtocolError):
        wire.parse(data)


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        (server.Welcome(device_id="enceinte-salon", room="salon", capabilities=("audio.capture",)),
         wire.Welcome("enceinte-salon", "salon", frozenset({"audio.capture"}))),
        (server.Welcome(device_id="enceinte-salon", room="salon", capabilities=("audio.capture",), voice=False),
         wire.Welcome("enceinte-salon", "salon", frozenset({"audio.capture"}), voice=False)),
        (server.BehaviorIntent(behavior=ServerBehavior.THINKING), wire.BehaviorIntent(Behavior.THINKING)),
        (server.ExpressionIntent(expression=ServerExpression.SIGH, intensity=0.4),
         wire.ExpressionIntent(Expression.SIGH, 0.4)),
        (server.BeatIntent(), wire.BeatIntent()),
        (server.IdentifyIntent(), wire.IdentifyIntent()),
        (server.TextIntent(text="Il fait 19 °C."), wire.TextIntent("Il fait 19 °C.", True)),
        (server.TextIntent(text="Je regarde…", final=False), wire.TextIntent("Je regarde…", False)),
        (server.TextIntent(text="x" * wire.SHOWN_MAX), wire.TextIntent("x" * wire.SHOWN_MAX)),
        (server.UpdateIntent(version="0.6.0"), wire.UpdateIntent("0.6.0")),
        (server.MediaOpenIntent(session="s" * 64, video=True, audio=False, max_s=3600),
         wire.MediaOpenIntent("s" * 64, True, False, 3600)),
        (server.MediaCloseIntent(session="s-1"), wire.MediaCloseIntent("s-1")),
        (server.SnapshotIntent(), wire.SnapshotIntent()),
        (server.ListenIntent(), wire.ListenIntent()),
        *((server.SleepIntent(reason=reason), wire.SleepIntent()) for reason in SleepReason),
        *((server.AcknowledgeIntent(meaning=m), wire.AcknowledgeIntent(Meaning(m.value))) for m in ServerMeaning),
    ],
    ids=["welcome", "welcome without voice", "behavior", "expression", "beat", "identify", "text", "text in progress",
         "longest text", "update", "media session", "end of a session", "still picture", "listen",
         *(f"sleep, {reason.value}" for reason in SleepReason),
         *(f"acknowledge, {meaning.value}" for meaning in ServerMeaning)],
)  # fmt: skip
def test_the_sdk_reads_what_the_server_sends(sent: server.Message, expected: object) -> None:
    data = json.loads(json.dumps(server.encode(sent, id="m-1")))
    assert wire.parse(data) == wire.Received("m-1", expected)  # ty: ignore[invalid-argument-type]


def test_the_manifest_the_sdk_sends_is_the_one_the_server_reads() -> None:
    assert server.Manifest.from_json(MANIFEST.to_json()).to_json() == MANIFEST.to_json()


def test_the_pairing_bodies_the_sdk_sends_follow_their_schemas(tmp_path: Any) -> None:
    """Every body sent while pairing, recorded on a scripted core, against the published schemas."""
    import asyncio

    import httpx

    from nestor_satellite.i18n import Messages
    from nestor_satellite.pairing import Pairing

    sent: list[tuple[str, Any]] = []
    answers = [
        httpx.Response(403, json={"error": "enrollment_refused", "detail": "no", "reason": "unknown"}),
        httpx.Response(201, json={"pairing_id": "p1", "status": "pending", "expires_at": "2026-10-30T12:00:00+00:00",
                                  "device_code": "042917"}),
        httpx.Response(200, json={"status": "pending"}),
        httpx.Response(200, json={"status": "approved"}),
        httpx.Response(200, json={"status": "approved", "token": "nst1_ok"}),
    ]  # fmt: skip

    def core(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            sent.append((request.url.path, json.loads(request.content)))
        return answers.pop(0)

    manifest = Manifest(MANIFEST.device, MANIFEST.capabilities, (PairingMethod.INPUT, PairingMethod.PROVISIONING))
    device = Pairing(manifest, messages=Messages("en"), enrollment="K7QF2M9X", poll_s=0.05)

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(core), base_url="http://n") as http:
            pairing = asyncio.create_task(device.pair(http))
            while len(answers) > 2:  # until it waits with its device code
                await asyncio.sleep(0.01)
            await device.enroll("ABCD2345", PairingMethod.INPUT)
            await pairing

    asyncio.run(scenario())
    schemas = {
        "/satellites/pairings": "pairing.request.json",
        "/satellites/pairings/p1/enrollment": "pairing.enrollment.json",
    }
    for path, body in sent:
        _validator(schemas[path]).validate(body)
    pair, enroll = "/satellites/pairings", "/satellites/pairings/p1/enrollment"
    assert [path for path, _ in sent] == [pair, pair, enroll], "with its code, without once refused, then the typed one"
    assert server.PairingRequest.from_json(sent[0][1]).enrollment_code == "K7QF2M9X"
    assert server.PairingRequest.from_json(sent[1][1]).enrollment_code is None
    assert server.EnrollmentProof.from_json(sent[2][1]).method.value == "enrollment.input"
