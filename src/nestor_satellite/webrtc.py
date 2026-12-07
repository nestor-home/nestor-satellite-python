"""A satellite's media over WebRTC (`pip install nestor-satellite[voice]`, or `[video]`): no data channel.

Voice: once its link is welcomed with `audio.capture` or `audio.playback` allowed, the satellite offers a peer
connection (`POST /satellites/{device_id}/audio`, its token as a bearer): the microphone goes to the core, the core's
voice comes back to the speaker. The connection lives with the link; the satellite offers again when it fails.

Sessions a person opens (`media`): asked by the core on the link, the satellite connects for that session
(`POST /satellites/{device_id}/media`, its token and the session's id), with the camera's video and, for a call, its
microphone while it plays what the core sends. It only ever connects out: it listens on no port.
"""

import asyncio
import fractions
import time
from collections.abc import Callable

import httpx
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from av import AudioFrame, AudioResampler

from nestor_satellite.audio import AudioSink, AudioSource, SilenceSource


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
        self._samples = 0
        self._started: float | None = None

    async def recv(self) -> AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        rate = self._source.sample_rate
        if self._started is None:
            self._started = time.monotonic()
        elif (wait := self._started + self._samples / rate - time.monotonic()) > 0:
            await asyncio.sleep(wait)
        pcm = await self._source.read()
        frame = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
        frame.planes[0].update(pcm)
        frame.sample_rate, frame.pts, frame.time_base = rate, self._samples, fractions.Fraction(1, rate)
        self._samples += len(pcm) // 2
        return frame


async def play(track: MediaStreamTrack, sink: AudioSink, *, on_played: Callable[[bytes], None] | None = None) -> None:
    """Feed an incoming WebRTC track to `sink`, resampled to its rate, until the track ends; `on_played` sees each
    chunk as it is played."""
    resampler = AudioResampler(format="s16", layout="mono", rate=sink.sample_rate)
    while True:
        try:
            frame = await track.recv()
        except MediaStreamError:
            return
        for mono in resampler.resample(frame):  # ty: ignore[invalid-argument-type]
            pcm = bytes(mono.planes[0])[: mono.samples * 2]
            if on_played is not None:
                on_played(pcm)
            await sink.write(pcm)


class WebRtcAudio:
    """The audio of one device: `connect` holds one peer connection until it fails."""

    def __init__(self, ice_servers: list[str] | None = None) -> None:
        """`ice_servers` (e.g. `["stun:stun.l.google.com:19302"]`) are only needed beyond the local network."""
        self._ice = [RTCIceServer(urls=url) for url in ice_servers or []]

    async def connect(
        self,
        http: httpx.AsyncClient,
        device_id: str,
        token: str,
        *,
        source: AudioSource | None,
        sink: AudioSink | None,
        on_played: Callable[[bytes], None] | None = None,
    ) -> None:
        """Offer, then exchange audio until the connection fails (returns) or is cancelled. `source`: what goes out,
        started and closed with this connection (silence without one: the core's turn taking expects a stream);
        `sink`: where the core's voice is played (dropped without one)."""
        microphone = source or SilenceSource()
        await microphone.start()  # a microphone that cannot open fails the offer before any connection
        peer = RTCPeerConnection(RTCConfiguration(iceServers=self._ice))
        ended = asyncio.Event()
        players: set[asyncio.Task[None]] = set()

        @peer.on("track")
        def incoming(track: MediaStreamTrack) -> None:
            players.add(asyncio.ensure_future(play(track, sink or _Drain(), on_played=on_played)))

        @peer.on("connectionstatechange")
        def state() -> None:
            if peer.connectionState in {"failed", "closed"}:
                ended.set()

        try:
            peer.addTrack(SourceTrack(microphone))
            await peer.setLocalDescription(await peer.createOffer())
            local = peer.localDescription
            response = await http.post(
                f"/satellites/{device_id}/audio",
                json={"sdp": local.sdp, "type": local.type},
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code == 401:
                raise TokenRefused
            answer = response.raise_for_status().json()
            await peer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            await ended.wait()
        finally:
            await peer.close()
            for player in players:
                player.cancel()
            await asyncio.gather(*players, return_exceptions=True)
            await microphone.close()


class WebRtcMedia:
    """The connections of the sessions a person opens: `connect` carries one until it ends."""

    def __init__(self, ice_servers: list[str] | None = None) -> None:
        self._ice = [RTCIceServer(urls=url) for url in ice_servers or []]

    async def connect(
        self,
        http: httpx.AsyncClient,
        device_id: str,
        token: str,
        session: str,
        *,
        video: MediaStreamTrack | None,
        source: AudioSource | None,
        sink: AudioSink | None,
    ) -> None:
        """Connect for `session` and carry it until the connection fails or closes (returns), or is cancelled.
        `video`: the camera's track; `source` and `sink` together, for a call: the microphone, opened for this
        session only, and the speaker the core's audio is played on."""
        peer = RTCPeerConnection(RTCConfiguration(iceServers=self._ice))
        ended = asyncio.Event()
        players: set[asyncio.Task[None]] = set()
        speaking = False

        @peer.on("track")
        def incoming(track: MediaStreamTrack) -> None:
            if track.kind == "audio" and sink is not None:
                players.add(asyncio.ensure_future(play(track, sink)))

        @peer.on("connectionstatechange")
        def state() -> None:
            if peer.connectionState in {"failed", "closed"}:
                ended.set()

        try:
            if video is not None:
                peer.addTrack(video)
            if source is not None and sink is not None:
                await source.start()
                speaking = True
                peer.addTrack(SourceTrack(source))  # sendrecv: the core's audio comes back on it
            await peer.setLocalDescription(await peer.createOffer())
            local = peer.localDescription
            response = await http.post(
                f"/satellites/{device_id}/media",
                json={"session": session, "sdp": local.sdp, "type": local.type},
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code in (401, 403):
                raise SessionRefused(response.text)
            answer = response.raise_for_status().json()
            await peer.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type=answer["type"]))
            await ended.wait()
        finally:
            await peer.close()
            for player in players:
                player.cancel()
            await asyncio.gather(*players, return_exceptions=True)
            if speaking:
                assert source is not None
                await source.close()


class _Drain(AudioSink):
    """No speaker: received audio is read (so the connection stays healthy) and dropped."""

    async def write(self, pcm: bytes) -> None: ...
