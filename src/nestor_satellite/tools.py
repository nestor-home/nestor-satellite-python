"""Tools a satellite offers to the assistant (`device.tools`): the core gives them to the model in the conversations
that go through this device, as `device_<name>`, and calls them with `intent.tool.call`.

    tools = Tools()

    @tools.tool("Nod the robot's head once, as a yes.", risk=Risk.WRITE)
    async def nod(arguments: dict[str, Any]) -> str:
        await robot.nod()
        return "nodded"

    Satellite(core, manifest, tokens=tokens, tools=tools)

The SDK checks the arguments against the tool's schema, runs the handler, answers with `observation.tool.result`
within `TOOL_TIMEOUT_S` (the core waits 10 s), and turns whatever goes wrong into the result's `error`, in English, for
the model: every call gets exactly one result. A tool runs on the event loop: it must not block it
(`asyncio.to_thread` for slow work). A handler still running at its limit is cancelled; the device stays busy with it
until it has really ended.

The SDK declares its own tools besides the application's: `volume` on every device that plays audio
(`nestor_satellite.volume`). An application cannot declare a tool of that name.

`jsonschema` is imported only once a tool is declared: a satellite without tools never loads it.
"""

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from nestor_satellite import wire
from nestor_satellite.engaged import Engagement, Use
from nestor_satellite.i18n import Messages
from nestor_satellite.protocol import TOOLS_MAX, ProtocolError, Risk, ToolSpec

logger = logging.getLogger(__name__)

TOOL_TIMEOUT_S = 9.0  # a handler still running then fails: its result reaches the core before its own 10 s
VOLUME = "volume"  # the SDK's own tool on a device that plays audio
BUILT_IN = frozenset({VOLUME})  # declared by the SDK, never by the application
NO_PARAMETERS: Mapping[str, Any] = {"type": "object", "properties": {}}

type Handler = Callable[[dict[str, Any]], Awaitable[str]]  # the arguments the model gave; what it reads back


@dataclass(frozen=True, slots=True)
class Tool:
    spec: ToolSpec
    handler: Handler

    def __post_init__(self) -> None:
        from jsonschema import Draft202012Validator, SchemaError

        if not inspect.iscoroutinefunction(self.handler):
            raise TypeError(f"the handler of {self.spec.name} is a coroutine function (`async def`)")
        try:
            Draft202012Validator.check_schema(dict(self.spec.parameters))
        except SchemaError as error:
            raise ProtocolError(f"the parameters of {self.spec.name} are not a JSON Schema: {error.message}") from None

    def invalid(self, arguments: dict[str, Any]) -> str | None:
        """Why `arguments` do not fit the tool's schema, or `None`; a schema that cannot be checked (a `$ref` to
        nothing) is a reason too."""
        from jsonschema import Draft202012Validator
        from jsonschema.exceptions import best_match

        try:
            error = best_match(Draft202012Validator(dict(self.spec.parameters)).iter_errors(arguments))
        except Exception as unchecked:
            return str(unchecked) or type(unchecked).__name__
        return None if error is None else error.message


class Tools:
    """The tools of a satellite, declared once before it runs, at most `TOOLS_MAX`, each name once."""

    def __init__(self, *tools: Tool) -> None:
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            self.add(tool)

    def add(self, tool: Tool) -> None:
        if tool.spec.name in BUILT_IN:
            raise ProtocolError(f"{tool.spec.name} is a tool the SDK declares itself: name yours otherwise")
        self._place(tool)

    def with_built_in(self, *tools: Tool) -> "Tools":
        """These tools and the SDK's own, which count within the `TOOLS_MAX`."""
        offered = Tools(*self)
        for tool in tools:
            offered._place(tool)
        return offered

    def _place(self, tool: Tool) -> None:
        if tool.spec.name in self._tools or len(self._tools) == TOOLS_MAX:
            raise ProtocolError(f"a satellite offers at most {TOOLS_MAX} tools, each name once")
        self._tools[tool.spec.name] = tool

    def tool(
        self,
        description: str,
        *,
        risk: Risk,
        parameters: Mapping[str, Any] = NO_PARAMETERS,
        name: str | None = None,
    ) -> Callable[[Handler], Handler]:
        """Declare the decorated coroutine as a tool, named after it unless `name` is given. `description` and the
        `parameters` (a JSON Schema object) are what the model reads; `risk`, what it does."""

        def declare(handler: Handler) -> Handler:
            spec = ToolSpec(name or getattr(handler, "__name__", ""), description, parameters, risk)
            self.add(Tool(spec, handler))
            return handler

        return declare

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    @property
    def specs(self) -> tuple[ToolSpec, ...]:
        return tuple(tool.spec for tool in self._tools.values())

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self) -> Iterator[Tool]:
        return iter(self._tools.values())


class ToolCalls:
    """The tool calls of one link: each runs in its own task and is answered once; the device counts as engaged
    (`Use.TOOL`) while a handler runs. The link closing cancels those still running: their results would have nowhere
    to go."""

    def __init__(
        self,
        tools: Tools,
        reply: Callable[[dict[str, Any]], None],
        *,
        engagement: Engagement,
        messages: Messages,
        timeout_s: float = TOOL_TIMEOUT_S,
    ) -> None:
        self._tools, self._reply, self._engagement = tools, reply, engagement
        self._messages, self._timeout_s = messages, timeout_s
        self._running: dict[str, asyncio.Task[None]] = {}  # by call id
        self._handlers: set[asyncio.Future[Any]] = set()  # each until it has really ended, answered or not

    def handle(self, call: wire.ToolCallIntent) -> None:
        """A call from the core; returns at once. A call id already running is the same call: answered once."""
        if call.call_id in self._running:
            return
        self._running[call.call_id] = task = asyncio.create_task(self._run(call))
        task.add_done_callback(lambda _: self._running.pop(call.call_id, None))

    async def close(self) -> None:
        tasks = [*self._running.values(), *self._handlers]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self, call: wire.ToolCallIntent) -> None:
        output, error = await self._outcome(call)
        if error is not None:
            logger.warning("%s", self._messages("tool-failed", name=call.name, error=error))
        self._reply(wire.tool_result(call.call_id, output=output, error=error))

    async def _outcome(self, call: wire.ToolCallIntent) -> tuple[str | None, str | None]:
        """What the call gave, or why it failed (in English, for the model)."""
        tool = self._tools.get(call.name)
        if tool is None:
            return None, f"this device has no tool {call.name}"
        if (invalid := tool.invalid(call.arguments)) is not None:
            return None, f"invalid arguments: {invalid}"
        handler = asyncio.ensure_future(tool.handler(call.arguments))
        self._handlers.add(handler)
        self._engagement.begin(Use.TOOL)
        handler.add_done_callback(self._ended)  # busy until it has really ended
        try:
            done, _ = await asyncio.wait({handler}, timeout=self._timeout_s)
        finally:
            if not handler.done():
                handler.cancel()  # its limit, or the link closing
        if not done:
            return None, f"did not finish within {self._timeout_s:g} s"
        if handler.cancelled():
            return None, "the tool failed"
        if (failure := handler.exception()) is not None:
            return None, str(failure) or "the tool failed"
        if not isinstance(output := handler.result(), str):
            return None, f"the tool gave {type(output).__name__}, not text"
        return output, None

    def _ended(self, handler: asyncio.Future[Any]) -> None:
        self._handlers.discard(handler)
        self._engagement.end(Use.TOOL)
        if not handler.cancelled():
            handler.exception()  # read: a handler that fails after its limit is not a stray error
