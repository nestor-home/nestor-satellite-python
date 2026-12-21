"""16-bit mono PCM in and out of PyAV's audio frames, and brought to another rate by libswresample. Needs PyAV, which
the `voice` and `wake` extras bring."""

from av import AudioFrame, AudioResampler


def frame(pcm: bytes, rate: int) -> AudioFrame:
    """16-bit mono PCM at `rate` as a frame."""
    out = AudioFrame(format="s16", layout="mono", samples=len(pcm) // 2)
    out.planes[0].update(pcm)
    out.sample_rate = rate
    return out


class Resampler:
    """Audio brought to 16-bit mono PCM at `rate`, chunk after chunk: filtered across the chunks' edges, so one
    resampler serves one stream."""

    def __init__(self, rate: int) -> None:
        self.rate = rate
        self._resampler: AudioResampler | None = None
        self._from = 0  # the rate the resampler was made for

    def __call__(self, pcm: bytes, sample_rate: int) -> bytes:
        """The next chunk of 16-bit mono PCM at `sample_rate`; as is when it is already at `rate`."""
        return pcm if sample_rate == self.rate else self.frame(frame(pcm, sample_rate))

    def frame(self, chunk: AudioFrame) -> bytes:
        """The next frame of the stream, of any sample format and layout."""
        if self._resampler is None or chunk.sample_rate != self._from:
            self._resampler = AudioResampler(format="s16", layout="mono", rate=self.rate)
            self._from = chunk.sample_rate
        return b"".join(_pcm(out) for out in self._resampler.resample(chunk))

    def flush(self) -> bytes:
        """The end of the stream: what the filter still holds."""
        return b"".join(_pcm(out) for out in self._resampler.resample(None)) if self._resampler is not None else b""


def resample(pcm: bytes, sample_rate: int, rate: int) -> bytes:
    """A whole sound of 16-bit mono PCM at `sample_rate`, brought to `rate`."""
    resampler = Resampler(rate)
    return resampler(pcm, sample_rate) + resampler.flush()


def _pcm(out: AudioFrame) -> bytes:
    return bytes(out.planes[0])[: out.samples * 2]
