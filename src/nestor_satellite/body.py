"""What a driver implements to carry out the core's intents. Every method has a no-op default:
override what the device can do.

Calls come from the network loop and must return at once: keep the state, animate elsewhere.
"""

from nestor_satellite.engaged import Use
from nestor_satellite.protocol import Behavior, Expression


class Body:
    def behavior(self, behavior: Behavior) -> None:
        """The assistant's attitude changed (idle, listening, thinking, speaking): show it until the next."""

    def expression(self, expression: Expression, intensity: float) -> None:
        """Perform an expression now: it arrives as the matching audio is played."""

    def beat(self) -> None:
        """A word is being played: a light speech accent."""

    def identify(self) -> None:
        """A person asks this device to make itself noticed for a few seconds (blink, wiggle, chime),
        to tell it apart from others. Declare `device.identify` when it does something."""

    def heartbeat(self) -> None:
        """The core was just heard from (a message or audio). A watchdog can rest the device when
        heartbeats stop."""

    def connected(self, up: bool) -> None:
        """The link to the core came up (welcomed) or went down."""

    def acknowledge(self) -> None:
        """A quick action a person asked succeeded: show it briefly (a nod), without a word. With a speaker, the SDK
        also plays its short chime."""

    def engaged(self, uses: frozenset[Use]) -> None:
        """What occupies the device changed: `uses` is the whole set now (awake to the conversation, a call, a person
        watching, a picture being taken, a tool running). Show that it is busy while it is not empty (a robot raises
        its head), and at rest once it is."""
