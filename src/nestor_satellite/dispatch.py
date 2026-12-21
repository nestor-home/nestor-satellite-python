"""What the satellite does with each message from the core: hand intents to the body (the assistant's
words to the text display, an update to the updates, media sessions and pictures to the sessions, listening and
sleeping to the microphone's gate, the household's wake word to its keeper, the ICE servers to the next WebRTC
connections, tool calls to the tools, an acknowledgement to the body and the speaker's cue, attention to the voice)
and acknowledge them, hand the welcome back to the link."""

import json
import logging
from collections.abc import Callable
from typing import Any

from nestor_satellite import wire
from nestor_satellite.body import Body
from nestor_satellite.protocol import Attention, Meaning, ProtocolError

logger = logging.getLogger(__name__)

type TextDisplay = Callable[[str, bool], None]  # shows the assistant's words (text, final); returns at once
type Media = Callable[[str, wire.MediaIntent], None]  # an intent's id and the intent; returns at once


class Dispatcher:
    def __init__(
        self,
        body: Body,
        reply: Callable[[dict[str, Any]], None],
        *,
        text_display: TextDisplay | None = None,
        update: Callable[[str], None] | None = None,
        media: Media | None = None,
        wake: Callable[[wire.WakeIntent], None] | None = None,
        wake_word: Callable[[wire.WakeSetting], None] | None = None,
        ice: Callable[[tuple[wire.IceServer, ...]], None] | None = None,
        tool: Callable[[wire.ToolCallIntent], None] | None = None,
        cue: Callable[[Meaning], None] | None = None,
        attention: Callable[[Attention], None] | None = None,
    ) -> None:
        self.body = body
        self._reply = reply
        self._text_display = text_display
        self._update = update
        self._media = media
        self._wake = wake
        self._wake_word = wake_word
        self._ice = ice
        self._tool = tool
        self._cue = cue
        self._attention = attention

    def handle(self, raw: str | bytes) -> wire.Welcome | None:
        """Carry out one message; the welcome is returned, everything else is handled here."""
        try:
            received = wire.parse(json.loads(raw))
        except (ValueError, ProtocolError) as error:
            logger.warning("ignoring an off-contract message from the core: %s", error)
            return None
        self.body.heartbeat()
        match received.message:
            case None:
                return None  # a newer message type: nothing to acknowledge
            case wire.Welcome() as welcome:
                return welcome
            case wire.BehaviorIntent(behavior=behavior):
                self.body.behavior(behavior)
            case wire.ExpressionIntent(expression=expression, intensity=intensity):
                self.body.expression(expression, intensity)
            case wire.IdentifyIntent():
                self.body.identify()
            case wire.TextIntent(text=text, final=final):
                if self._text_display is not None:
                    self._text_display(text, final)
            case wire.UpdateIntent(version=version):
                if self._update is not None:
                    self._update(version)
            case wire.MediaOpenIntent() | wire.MediaCloseIntent() | wire.SnapshotIntent() as media:
                if self._media is not None:
                    self._media(received.id, media)
            case wire.ListenIntent() | wire.SleepIntent() as waking:
                if self._wake is not None:
                    self._wake(waking)
            case wire.WakeWordIntent(setting=setting):
                if self._wake_word is not None:
                    self._wake_word(setting)
            case wire.IceIntent(servers=servers):
                if self._ice is not None:
                    self._ice(servers)
            case wire.ToolCallIntent() as call:
                if self._tool is not None:
                    self._tool(call)
            case wire.AcknowledgeIntent(meaning=meaning):
                self.body.acknowledge(meaning)
                if self._cue is not None:
                    self._cue(meaning)
            case wire.AttentionIntent(attention=attention):
                if self._attention is not None:
                    self._attention(attention)
            case _:  # the last intent: a beat
                self.body.beat()
        self._reply(wire.ack(received.id))
        return None
