"""A TURN server over UDP on a local port, as coturn answers: only under long-term credentials (a 401 with its realm
and nonce first). It keeps each username whose request it could authenticate with the credential it knows for it; it
relays nothing."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from typing import Any

from aioice import stun
from aioice.turn import make_integrity_key

REALM = "nestor.test"
NONCE = b"0123456789abcdef"


class Turn(asyncio.DatagramProtocol):
    def __init__(self, credentials: dict[str, str]) -> None:
        self.credentials = credentials  # the credential of each username it knows
        self.authenticated: list[str] = []  # in the order of their first authenticated request
        self.port = 0
        self._transport: asyncio.DatagramTransport | None = None

    @contextlib.asynccontextmanager
    async def serving(self) -> AsyncGenerator["Turn"]:
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(lambda: self, local_addr=("127.0.0.1", 0))
        self.port = transport.get_extra_info("sockname")[1]
        try:
            yield self
        finally:
            transport.close()

    def connection_made(self, transport: Any) -> None:
        self._transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        try:
            request = stun.parse_message(data)
        except ValueError:
            return  # channel data: relayed nowhere
        if request.message_class != stun.Class.REQUEST:
            return
        answer = stun.Message(request.message_method, stun.Class.RESPONSE, request.transaction_id)
        username = str(request.attributes.get("USERNAME"))
        known = self.credentials.get(username)
        key = make_integrity_key(username, REALM, known) if known is not None else b""
        if not key or not request.check_message_integrity(key):
            answer.message_class = stun.Class.ERROR
            answer.attributes.update({"ERROR-CODE": (401, "Unauthorized"), "REALM": REALM, "NONCE": NONCE})
            return self._send(answer, addr)
        if username not in self.authenticated:
            self.authenticated.append(username)
        if request.message_method in (stun.Method.ALLOCATE, stun.Method.REFRESH):
            answer.attributes["LIFETIME"] = request.attributes.get("LIFETIME", 600)
        if request.message_method == stun.Method.ALLOCATE:
            answer.attributes["XOR-RELAYED-ADDRESS"] = ("127.0.0.1", self.port + 1)
            answer.attributes["XOR-MAPPED-ADDRESS"] = addr
        answer.add_message_integrity(key)
        self._send(answer, addr)

    def _send(self, message: stun.Message, addr: tuple[str, int]) -> None:
        assert self._transport is not None
        self._transport.sendto(bytes(message), addr)
