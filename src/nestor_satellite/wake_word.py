"""The household's wake word on the device, rule W7 of `nestor.satellite/1`: the device listens for the word the
core last gave (`welcome.wake`, `intent.wake_word`), with the model trained for it when there is one, and says what it
listens with (`observation.wake_word`).

A model is fetched from the core (`GET /satellites/{id}/wake-model/{sha256}`, with the device's token), checked against
its SHA-256 and kept on disk by its digest; a file that does not match is never used. When the model cannot be fetched,
checked or loaded, the device spots the same word by keywords and says why. Without engines (no `wake` extra), it
listens for no word and says so (`engine: none`).

Before the core gives a word (not yet paired, or a core that does not give one), the device listens for its own:
`--wake-word`, and `--wake-model` trained for it. Once the core gives one, the core's wins.
"""

import asyncio
import hashlib
import logging
import tempfile
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from nestor_satellite import wire
from nestor_satellite.i18n import Messages
from nestor_satellite.protocol import WakeEngine
from nestor_satellite.wake import WakeEngines, WakeGate, WakeWord

logger = logging.getLogger(__name__)

type Report = Callable[[dict[str, Any]], bool]  # sends `observation.wake_word`; False when it cannot go
type Checked = Callable[[], Awaitable[Path]]  # the model's file, checked


@dataclass(frozen=True, slots=True)
class Listening:
    """What the device listens with, for which word and model."""

    word: str | None
    model: str | None  # the model's digest, or its path when the device was given a file
    engine: WakeEngine
    error: str | None = None


class WakeWords:
    """Keeps the gate listening for the household's word (W7). Each new word or model replaces the one being applied."""

    def __init__(self, gate: WakeGate, engines: WakeEngines | None, *, models: Path, messages: Messages) -> None:
        """`models`: where checked models are kept, by their digest."""
        self._gate, self.engines, self._models, self._messages = gate, engines, models, messages
        self.listening = Listening(None, None, WakeEngine.NONE)
        self._applying: asyncio.Task[None] | None = None
        self._given = False  # the core gave a word: the device's own no longer applies

    def local(self, word: str, model: Path | None = None) -> None:
        """The device's own word and model, until the core gives one."""
        self._start(self._local(word, model))

    def given(self, setting: wire.WakeSetting, http: httpx.AsyncClient, url: str, token: str, report: Report) -> None:
        """The core's word (`url`: where its model is fetched from, by digest). Reported once applied."""
        self._given = True
        self._start(self._given_by_core(setting, http, url, token, report))

    async def close(self) -> None:
        if self._applying is not None:
            self._applying.cancel()
            await asyncio.gather(self._applying, return_exceptions=True)

    def _start(self, applying: Coroutine[Any, Any, None]) -> None:
        if self._applying is not None:
            self._applying.cancel()  # a newer word: the older one is never applied
        self._applying = asyncio.create_task(applying)

    async def _local(self, word: str, model: Path | None) -> None:
        listening = await self._build(word, str(model) if model else None, (lambda: _ready(model)) if model else None)
        if not self._given:
            self._apply(listening, word, None)

    async def _given_by_core(
        self, setting: wire.WakeSetting, http: httpx.AsyncClient, url: str, token: str, report: Report
    ) -> None:
        model = setting.model

        async def fetched() -> Path:
            assert model is not None
            return await self._fetch(model, http, f"{url}/{model.sha256}", token)

        digest = model.sha256 if model else None
        listening = await self._build(setting.word, digest, fetched if model else None)
        self._apply(listening, setting.word, report)

    async def _build(self, word: str, model: str | None, path: Checked | None) -> tuple[Listening, WakeWord | None]:
        """What listens for `word`: its model when there is one (`path` gives its checked file), else keywords."""
        current = self.listening
        if (current.word, current.model, current.error) == (
            word,
            model,
            None,
        ) and current.engine is not WakeEngine.NONE:
            return current, None  # already listening for it as asked: nothing to build
        if self.engines is None:
            return Listening(word, model, WakeEngine.NONE), None
        error = None
        if path is not None:
            try:
                built = await asyncio.to_thread(self.engines.model, word, await path())
                return Listening(word, model, WakeEngine.MODEL), built
            except Exception as error_:
                error = str(error_) or type(error_).__name__
                logger.warning("%s", self._messages("wake-model-failed", error=error))
        try:
            built = await asyncio.to_thread(self.engines.keywords, word)
        except Exception as failure:
            why = str(failure) or type(failure).__name__
            logger.warning("%s", self._messages("wake-word-failed", word=word, error=why))
            return Listening(word, model, WakeEngine.NONE, error or why), None
        return Listening(word, model, WakeEngine.KEYWORDS, error), built

    def _apply(self, built: tuple[Listening, WakeWord | None], word: str, report: Report | None) -> None:
        listening, detector = built
        if listening is not self.listening:  # a new detector, or none
            self._gate.listen_for(detector)
            self.listening = listening
        if report is not None:
            report(wire.wake_word(word, listening.engine, listening.error))

    async def _fetch(self, model: wire.WakeModel, http: httpx.AsyncClient, url: str, token: str) -> Path:
        """The model, from the disk when a checked copy is there, else from the core; checked by its digest."""
        path = self._models / f"{model.sha256}.onnx"
        if path.is_file() and await asyncio.to_thread(_sha256, path) == model.sha256:
            return path
        self._models.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self._models, suffix=".part", delete=False) as part:
            received = Path(part.name)
            try:
                digest = hashlib.sha256()
                async with http.stream("GET", url, headers={"Authorization": f"Bearer {token}"}) as response:
                    if response.status_code != 200:
                        raise ValueError(f"the core answered {response.status_code} for the model")
                    async for chunk in response.aiter_bytes():
                        digest.update(chunk)
                        part.write(chunk)
                        if part.tell() > model.size:
                            raise ValueError(f"the model is larger than its {model.size} bytes")
                if part.tell() != model.size or digest.hexdigest() != model.sha256:
                    raise ValueError(f"the model received does not match its SHA-256 {model.sha256}")
                part.close()
                received.replace(path)
            finally:
                received.unlink(missing_ok=True)
        return path


async def _ready(model: Path) -> Path:
    if not model.is_file():
        raise ValueError(f"no wake word model at {model}")
    return model


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()
