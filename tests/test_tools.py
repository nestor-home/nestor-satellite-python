"""The device's own tools (`device.tools`): what a driver declares, and how the SDK answers each `intent.tool.call`."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from nestor_satellite import (
    AUDIO_PLAYBACK,
    TEXT_DISPLAY,
    TOOLS,
    Capability,
    Device,
    Manifest,
    ProtocolError,
    RecordingSink,
    Risk,
    Satellite,
    TokenStore,
    Tool,
    Tools,
    ToolSpec,
    Use,
    wire,
)
from nestor_satellite.engaged import Engagement
from nestor_satellite.i18n import Messages
from nestor_satellite.tools import NO_PARAMETERS, ToolCalls

from .core import Core
from .test_client import Screen, linked, recorded, running

DANGLING = {"type": "object", "properties": {"x": {"$ref": "#/$defs/missing"}}}
NOWHERE = "PointerToNowhere: '/$defs/missing'"
DIRECTION = {"type": "object", "properties": {"direction": {"enum": ["left", "right"]}}, "required": ["direction"]}


def toolbox() -> Tools:
    tools = Tools()

    @tools.tool("Turn the head toward a direction.", risk=Risk.WRITE, parameters=DIRECTION)
    async def look_toward(arguments: dict[str, Any]) -> str:
        return f"looking {arguments['direction']}"

    @tools.tool("Nod once.", risk=Risk.WRITE)
    async def nod(arguments: dict[str, Any]) -> str:
        raise RuntimeError("the motors are off")

    @tools.tool("Wait for ever.", risk=Risk.READ, name="stall")
    async def _stall(arguments: dict[str, Any]) -> str:
        await asyncio.Event().wait()
        return ""

    @tools.tool("Gives no text.", risk=Risk.READ)
    async def mute(arguments: dict[str, Any]) -> str:
        return None  # ty: ignore[invalid-explicit-return]

    @tools.tool("Fails without a word.", risk=Risk.READ)
    async def shrug(arguments: dict[str, Any]) -> str:
        raise RuntimeError

    @tools.tool("Points to a definition it lacks.", risk=Risk.READ, parameters=DANGLING)
    async def dangling(arguments: dict[str, Any]) -> str:
        return "ran"

    @tools.tool("Takes its time to stop.", risk=Risk.WRITE)
    async def park(arguments: dict[str, Any]) -> str:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.3)  # the motors come to rest
        return "parked"

    return tools


class Calls:
    def __init__(self, timeout_s: float = 5.0) -> None:
        self.sent: list[dict[str, Any]] = []
        self.engaged: list[frozenset[Use]] = []
        self.calls = ToolCalls(toolbox(), self.sent.append, engagement=Engagement(self.engaged.append),
                               messages=Messages("en"), timeout_s=timeout_s)  # fmt: skip

    async def result(self, name: str, arguments: dict[str, Any], call_id: str = "c-1") -> dict[str, Any]:
        self.calls.handle(wire.ToolCallIntent(call_id, name, arguments))
        async with asyncio.timeout(5):
            while not self.sent:
                await asyncio.sleep(0.01)
        [result] = self.sent
        assert result["type"] == "observation.tool.result"
        return result["payload"]


@pytest.mark.parametrize(
    ("name", "arguments", "expected", "ran"),
    [
        ("look_toward", {"direction": "left"}, {"output": "looking left"}, True),
        ("look_toward", {"direction": "up"}, {"error": "invalid arguments: 'up' is not one of ['left', 'right']"},
         False),
        ("look_toward", {}, {"error": "invalid arguments: 'direction' is a required property"}, False),
        ("dangling", {"x": 1}, {"error": f"invalid arguments: {NOWHERE} does not exist within {DANGLING}"}, False),
        ("nod", {}, {"error": "the motors are off"}, True),
        ("shrug", {}, {"error": "the tool failed"}, True),
        ("mute", {}, {"error": "the tool gave NoneType, not text"}, True),
        ("dance", {}, {"error": "this device has no tool dance"}, False),
    ],
    ids=["its output", "arguments off its schema", "a missing argument", "a schema that cannot be checked",
         "a failing handler", "a handler failing without a word", "no text", "an unknown tool"],
)  # fmt: skip
async def test_each_call_is_answered_once_with_its_output_or_why_it_failed(
    name: str, arguments: dict[str, Any], expected: dict[str, str], ran: bool
) -> None:
    calls = Calls()
    assert await calls.result(name, arguments) == {"call_id": "c-1", **expected}
    await asyncio.sleep(0.05)
    assert len(calls.sent) == 1
    assert calls.engaged == ([{Use.TOOL}, set()] if ran else []), "busy only while a handler runs"


async def test_a_tool_still_running_at_its_limit_fails_then_keeps_the_device_busy_until_it_has_ended() -> None:
    calls = Calls(timeout_s=0.1)
    assert await calls.result("park", {}) == {"call_id": "c-1", "error": "did not finish within 0.1 s"}
    assert calls.engaged == [{Use.TOOL}], "still stopping: still busy"
    async with asyncio.timeout(5):
        while calls.engaged[-1]:
            await asyncio.sleep(0.01)
    assert len(calls.sent) == 1, "what it gave after its limit goes nowhere"


async def test_calls_still_running_when_the_link_closes_end_unanswered() -> None:
    calls = Calls()
    calls.calls.handle(wire.ToolCallIntent("c-1", "stall", {}))
    calls.calls.handle(wire.ToolCallIntent("c-2", "stall", {}))
    calls.calls.handle(wire.ToolCallIntent("c-1", "stall", {}))  # the same call again: run once
    await asyncio.sleep(0.05)
    await calls.calls.close()
    assert calls.sent == [] and calls.engaged == [{Use.TOOL}, set()], "one tool use, for both calls"


def test_a_tool_is_declared_within_the_protocols_limits() -> None:
    tools = Tools()

    async def handler(arguments: dict[str, Any]) -> str:
        return ""

    def blocking(arguments: dict[str, Any]) -> str:
        return ""

    with pytest.raises(ProtocolError, match="name"):
        tools.tool("Up.", risk=Risk.WRITE, name="Look-Up")(handler)
    with pytest.raises(ProtocolError, match="description"):
        tools.tool("", risk=Risk.WRITE, name="up")(handler)
    with pytest.raises(ProtocolError, match="type object"):
        tools.tool("Up.", risk=Risk.WRITE, name="up", parameters={"type": "string"})(handler)
    with pytest.raises(TypeError, match="async def"):
        tools.tool("Up.", risk=Risk.WRITE, name="up")(blocking)  # ty: ignore[invalid-argument-type]
    with pytest.raises(ProtocolError, match="not a JSON Schema"):
        tools.tool("Up.", risk=Risk.WRITE, name="up", parameters={"type": "object", "required": "x"})(handler)
    for index in range(20):
        tools.tool("Up.", risk=Risk.READ, name=f"up_{index}")(handler)
    with pytest.raises(ProtocolError, match="at most 20 tools, each name once"):
        tools.tool("Up.", risk=Risk.READ, name="up_20")(handler)
    with pytest.raises(ProtocolError, match="each name once"):
        Tools(*list(tools)[:1], *list(tools)[:1])
    device, specs = Device("reachy-salon", "reachy-mini", "salon"), Tools(*list(tools)[:2]).specs
    with pytest.raises(ProtocolError, match="tools are declared with"):
        Manifest(device, tools=specs)
    with pytest.raises(ProtocolError, match="each name once"):
        Manifest(device, (Capability(TOOLS),), tools=specs[:1] * 2)


def test_tools_given_to_the_satellite_are_declared_in_its_manifest(tmp_path: Path) -> None:
    device = Device("reachy-salon", "reachy-mini", "salon")
    satellite = Satellite("http://n:8471", Manifest(device), tokens=TokenStore(tmp_path / "t"), environ={},
                          tools=toolbox())  # fmt: skip
    sent = satellite.manifest.to_json()
    assert {"name": TOOLS} in sent["capabilities"]
    assert sent["tools"][0] == {"name": "look_toward", "description": "Turn the head toward a direction.",
                                "parameters": DIRECTION, "risk": "write"}  # fmt: skip
    assert [t["name"] for t in sent["tools"]] == ["look_toward", "nod", "stall", "mute", "shrug", "dangling", "park"]
    plain = Satellite("http://n:8471", Manifest(device), tokens=TokenStore(tmp_path / "t"), environ={}, tools=Tools())
    assert "tools" not in plain.manifest.to_json() and TOOLS not in plain.manifest.names, "none: absent, never empty"
    with pytest.raises(ValueError, match="follow from what the satellite is given"):
        Satellite("http://n:8471", Manifest.of(device, TOOLS), tokens=TokenStore(tmp_path / "t"), environ={})


async def test_a_call_no_tool_of_the_device_may_answer_is_answered_with_why(tmp_path: Path) -> None:
    """Here a device without tools; one whose tools the household did not allow is answered the same way."""
    async with Core().serving() as core:
        device = linked(core, tmp_path, await core.enrollment([TEXT_DISPLAY]), text_display=lambda *_: None)
        async with running(device):
            link = await core.next_link()
            await link.send_raw("intent.tool.call", {"call_id": "c-1", "name": "nod", "arguments": {}}, "call-1")
            result = await link.next_of("observation.tool.result")
    assert result["payload"] == {"call_id": "c-1", "error": "this device's tools are not allowed"}


VOLUME = {"name": "volume", "description": "Turn this device's sound up or down, or set it to a level from 0 to 100.",
          "parameters": {"type": "object",
                         "properties": {"change": {"type": "string", "enum": ["up", "down", "set"]},
                                        "level": {"type": "integer", "minimum": 0, "maximum": 100}},
                         "required": ["change"], "additionalProperties": False},
          "risk": "write"}  # fmt: skip


def test_a_device_that_plays_audio_offers_the_volume_and_no_application_may_declare_it(tmp_path: Path) -> None:
    device = Device("enceinte-salon", "esp32", "salon")
    speaker = Satellite("http://n:8471", Manifest(device), tokens=TokenStore(tmp_path / "t"), environ={},
                        sink=RecordingSink(), tools=toolbox())  # fmt: skip
    sent = speaker.manifest.to_json()
    assert {"name": TOOLS} in sent["capabilities"] and VOLUME in sent["tools"], "beside the application's own"
    assert speaker.volume is not None and speaker.volume.level == 100, "the sound unchanged until changed"
    silent = Satellite("http://n:8471", Manifest(device), tokens=TokenStore(tmp_path / "t"), environ={})
    assert TOOLS not in silent.manifest.names and silent.volume is None, "nothing to turn up"

    async def handler(arguments: dict[str, Any]) -> str:
        return ""

    with pytest.raises(ProtocolError, match="volume is a tool the SDK declares itself"):
        Tools().tool("Louder.", risk=Risk.WRITE, name="volume")(handler)
    full = Tools(*(Tool(ToolSpec(f"t_{i}", "T.", NO_PARAMETERS, Risk.READ), handler) for i in range(20)))
    with pytest.raises(ProtocolError, match="at most 20 tools"):
        Satellite("http://n:8471", Manifest(device), tokens=TokenStore(tmp_path / "t"), environ={},
                  sink=RecordingSink(), tools=full)  # fmt: skip


def at(pcm: bytes, level: int) -> bytes:
    """`pcm` at a volume level, by the contract: each sample times level / 100, towards zero."""
    samples = [int.from_bytes(pcm[i : i + 2], "little", signed=True) for i in range(0, len(pcm), 2)]
    return b"".join(int(s * level / 100).to_bytes(2, "little", signed=True) for s in samples)


async def test_the_volume_tool_sets_the_level_of_what_the_device_plays_and_a_restart_keeps_it(tmp_path: Path) -> None:
    calls = [
        ({"change": "set", "level": 10}, {"output": "The volume is now 10."}),
        ({"change": "down"}, {"output": "The volume is now 0."}),
        ({"change": "up", "level": 90}, {"output": "The volume is now 15."}),
        ({"change": "up"}, {"output": "The volume is now 30."}),
        ({"change": "set"}, {"error": "invalid arguments: set needs a level"}),
        ({"change": "set", "level": 101}, {"error": "invalid arguments: 101 is greater than the maximum of 100"}),
    ]
    cue = recorded("done.wav")
    async with Core().serving() as core:
        sink = RecordingSink(16_000)
        device = linked(core, tmp_path, await core.enrollment(), sink=sink, display=Screen())
        async with running(device):
            link = await core.next_link()
            assert AUDIO_PLAYBACK in link.allowed and TOOLS in link.allowed
            for index, (arguments, expected) in enumerate(calls):
                call = {"call_id": f"c-{index}", "name": "volume", "arguments": arguments}
                await link.send_raw("intent.tool.call", call, f"call-{index}")
                result = await link.next_of("observation.tool.result")
                assert result["payload"] == {"call_id": f"c-{index}", **expected}
            await link.send_raw("intent.acknowledge", {"meaning": "done"}, "ok-1")
            await link.next_of("ack")
            await asyncio.sleep(0.5)
        assert bytes(sink.played) == at(cue, 30), "everything it plays, at its level"

        sink = RecordingSink(16_000)
        restarted = linked(core, tmp_path, None, sink=sink, display=Screen())  # the same state file, paired
        assert restarted.volume is not None and restarted.volume.level == 30, "kept across a restart"
        assert restarted.volume.set(140) == 100 and restarted.volume.set(0) == 0, "the application's buttons too"
        async with running(restarted):
            link = await core.next_link()
            await link.send_raw("intent.acknowledge", {"meaning": "done"}, "ok-2")
            await link.next_of("ack")
            await asyncio.sleep(0.5)
    assert bytes(sink.played) == bytes(len(cue)), "level 0 is silence"
