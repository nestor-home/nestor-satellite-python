"""A satellite's media over WebRTC (`pip install nestor-satellite[voice]`, or `[video]`): no data channel.

Voice: once its link is welcomed with `audio.capture` or `audio.playback` allowed, the satellite offers a peer
connection (`POST /satellites/{device_id}/audio`, its token as a bearer): the microphone goes to the core, the core's
voice comes back to the speaker. The connection lives with the link; the satellite offers again when it fails.

Sessions a person opens (`media`): asked by the core on the link, the satellite connects for that session
(`POST /satellites/{device_id}/media`, its token and the session's id), with the camera's video and, for a call, its
microphone while it plays what the core sends. It only ever connects out: it listens on no port.

How each connection reaches the core (R1): with exactly the ICE servers the core gave last (`welcome.ice`, then each
`intent.ice`), none other; without any, directly. A connection keeps the servers it started with, but the voice's: made
with older servers, it is made again with the latest once the device is at rest (the satellite does). aiortc uses only
the first STUN and the first TURN server among them (a TURN over UDP or TCP, or TLS over TCP; no STUN over TLS), and
reads no IPv6 address: such an address is left aside.
"""

import asyncio
import fractions
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence

import httpx
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from aiortc.rtcicetransport import parse_stun_turn_uri
from av import AudioFrame

from nestor_satellite.audio import AudioSink, AudioSource, SilenceSource
from nestor_satellite.resampling import Resampler, frame
from nestor_satellite.wire import IceServer


class TokenRefused(Exception):
    """The core answered 401: it does not know this token any more."""


class SessionRefused(Exception):
    """The core refused to connect a media session: it no longer waits for it, or the token is not known."""


class SourceTrack(MediaStreamTrack):
    """An `AudioSource` as an outgoing WebRTC track, paced in real time."""

    kind = "audio"

    def __init__(self, source: AudioSource) -> None:
        super().__init__()
        self._source = source
        self._rate = source.sample_rate
        self._time_base = fractions.Fraction(1, self._rate)
        self._samples = 0
        self._started: float | None = None

    async def recv(self) -> AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        if self._started is None:
            self._started = time.monotonic()
        elif (wait := self._started + self._samples / self._rate - time.monotonic()) > 0:
            await asyncio.sleep(wait)
        pcm = await self._source.read()
        out = frame(pcm, self._rate)
        out.pts, out.time_base = self._samples, self._time_base
        self._samples += len(pcm) // 2
        return out


async def play(track: MediaStreamTrack, sink: AudioSink, *, on_played: Callable[[bytes], None] | None = None) -> None:
    """Feed an incoming WebRTC track to `sink`, resampled to its rate, until the track ends; `on_played` sees each
    chunk as it is played."""
    resampler = Resampler(sink.sample_rate)
    while True:
        try:
            received = await track.recv()
        except MediaStreamError:
            return
        if pcm := resampler.frame(received):  # ty: ignore[invalid-argument-type]
            if on_played is not None:
                on_played(pcm)
            await sink.write(pcm)


class WebRtcAudio:
    """The audio of one device: `connect` holds one peer connection until it fails."""

    async def connect(
        self,
        http: httpx.AsyncClient,
        device_id: str,
        token: str,
        *,
        ice: Sequence[IceServer],
        source: AudioSource | None,
        sink: AudioSink | None,
        on_played: Callable[[bytes], None] | None = None,
    ) -> None:
        """Offer, then exchange audio until the connection fails (returns) or is cancelled. `ice`: the core's servers;
        `source`: what goes out, started and closed with this connection (silence without one: the core's turn taking
        expects a stream); `sink`: where the core's voice is played (dropped without one)."""
        microphone = source or SilenceSource()
        await microphone.start()  # a microphone that cannot open fails before any connection
        peer = None
        try:
            peer = _Peer(ice, lambda track: play(track, sink or _Drain(), on_played=on_played))
            peer.connection.addTrack(SourceTrack(microphone))
            if not await peer.carry(http, f"/satellites/{device_id}/audio", token, {}, refused={401: TokenRefused}):
                raise ConnectionError("the audio connection never connected")  # the next try waits longer
        finally:
            if peer is not None:
                await peer.close()
            await microphone.close()


class WebRtcMedia:
    """The connections of the sessions a person opens: `connect` carries one until it ends."""

    async def connect(
        self,
        http: httpx.AsyncClient,
        device_id: str,
        token: str,
        session: str,
        *,
        ice: Sequence[IceServer],
        video: MediaStreamTrack | None,
        source: AudioSource | None,
        sink: AudioSink | None,
    ) -> None:
        """Connect for `session` and carry it until the connection fails or closes (returns), or is cancelled.
        `ice`: the core's servers; `video`: the camera's track; `source` and `sink` together, for a call: the
        microphone, opened for this session only, and the speaker the core's audio is played on."""
        peer = _Peer(ice, lambda track: play(track, sink) if track.kind == "audio" and sink is not None else None)
        speaking = None  # the call's microphone, once it opened
        try:
            if video is not None:
                peer.connection.addTrack(video)
            if source is not None and sink is not None:
                await source.start()
                speaking = source
                peer.connection.addTrack(SourceTrack(source))  # sendrecv: the core's audio comes back on it
            refused = {401: SessionRefused, 403: SessionRefused}
            await peer.carry(http, f"/satellites/{device_id}/media", token, {"session": session}, refused=refused)
        finally:
            await peer.close()
            if speaking is not None:
                await speaking.close()


def _servers(ice: Sequence[IceServer]) -> list[RTCIceServer]:
    """The core's servers as aiortc takes them (none: not aiortc's defaults). An address aiortc cannot read (an IPv6
    host) is left aside: aiortc would refuse the whole connection for it."""
    servers = []
    for server in ice:
        if urls := [url for url in server.urls if _readable(url)]:
            servers.append(RTCIceServer(urls, server.username, server.credential))
    return servers


def _readable(url: str) -> bool:
    try:
        parse_stun_turn_uri(url)
    except ValueError:
        return False
    return True


class _Peer:
    """One peer connection the device offers to the core: `carry` holds it until it fails or closes, `close` ends it
    and what plays its incoming tracks."""

    def __init__(self, ice: Sequence[IceServer], player: Callable[[MediaStreamTrack], Awaitable[None] | None]) -> None:
        self.connection = RTCPeerConnection(RTCConfiguration(iceServers=_servers(ice)))
        self._ended = asyncio.Event()
        self._connected = False
        self._players: set[asyncio.Future[None]] = set()

        @self.connection.on("track")
        def incoming(track: MediaStreamTrack) -> None:
            if (playing := player(track)) is not None:
                self._players.add(asyncio.ensure_future(playing))

        @self.connection.on("connectionstatechange")
        def state() -> None:
            if self.connection.connectionState == "connected":
                self._connected = True
            elif self.connection.connectionState in {"failed", "closed"}:
                self._ended.set()

    async def carry(
        self,
        http: httpx.AsyncClient,
        path: str,
        token: str,
        body: dict[str, str],
        *,
        refused: Mapping[int, type[Exception]],
    ) -> bool:
        """Offer at `path` with `body` and hold the connection until it ends; `refused` names what an answer's status
        means the core will not connect. Whether it ever connected."""
        await self.connection.setLocalDescription(await self.connection.createOffer())
        local = self.connection.localDescription
        response = await http.post(
            path, json=body | {"sdp": local.sdp, "type": local.type}, headers={"Authorization": f"Bearer {token}"}
        )
        if (refusal := refused.get(response.status_code)) is not None:
            raise refusal(response.text)
        answer = response.raise_for_status().json()
        await self.connection.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
        await self._ended.wait()
        return self._connected

    async def close(self) -> None:
        await self.connection.close()
        for player in self._players:
            player.cancel()
        await asyncio.gather(*self._players, return_exceptions=True)


class _Drain(AudioSink):
    """No speaker: received audio is read (so the connection stays healthy) and dropped."""

    async def write(self, pcm: bytes) -> None: ...
