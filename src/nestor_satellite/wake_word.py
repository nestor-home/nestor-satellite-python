"""The household's wake word on the device, rule W7 of `nestor.satellite/1`: the device listens for the word, its
variants and at the sensitivity the core last gave (`welcome.wake`, `intent.wake_word`), with the model trained for it
when it has an engine for the model's format, and says what it listens with (`observation.wake_word`).

A model is fetched only for a format the device has an engine for (`WakeEngines.models`), from the core
(`GET /satellites/{id}/wake-model/{sha256}`, with the device's token), checked against its size and SHA-256 and kept on
disk by its digest; a file that does not match is never kept nor used. When the format has no engine here, or the model
cannot be fetched, checked or loaded, the device spots the same word and variants by keywords and says why. Without
engines (no `wake` extra), it listens for no word and says so (`engine: none`), naming a model it cannot read.

Before the core gives a word (not yet paired, or a core that does not give one), the device listens for its own:
`--wake-word`. Once the core gives one, the core's wins.
"""

import asyncio
import hashlib
import logging
import tempfile
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx

from nestor_satellite import wire
from nestor_satellite.i18n import Messages
from nestor_satellite.protocol import WakeEngine
from nestor_satellite.wake import ModelFile, WakeEngines, WakeGate, WakeSpec, WakeWord

logger = logging.getLogger(__name__)

type Report = Callable[[dict[str, Any]], bool]  # sends `observation.wake_word`; False when it cannot go


@dataclass(frozen=True, slots=True)
class Listening:
    """What the device listens with, for which word, variants, sensitivity and model (its digest)."""

    asked: tuple[str, tuple[str, ...], float, str | None] | None
    engine: WakeEngine
    error: str | None = None


@dataclass(frozen=True, slots=True)
class _Offered:
    """The household's model, and where it is fetched from."""

    model: wire.WakeModel
    http: httpx.AsyncClient
    url: str  # without the digest
    token: str


class WakeWords:
    """Keeps the gate listening for the household's word (W7). Each new word or model replaces the one being applied."""

    def __init__(self, gate: WakeGate, engines: WakeEngines | None, *, models: Path, messages: Messages) -> None:
        """`models`: where checked models are kept, by their digest."""
        self._gate, self.engines, self._models, self._messages = gate, engines, models, messages
        self.listening = Listening(None, WakeEngine.NONE)
        self._applying: asyncio.Task[None] | None = None
        self._given = False  # the core gave a word: the device's own no longer applies

    def local(self, spec: WakeSpec) -> None:
        """The device's own word, until the core gives one."""
        self._start(self._local(spec))

    def given(self, setting: wire.WakeSetting, http: httpx.AsyncClient, url: str, token: str, report: Report) -> None:
        """The core's word (`url`: where its model is fetched from, by digest). Reported once applied."""
        self._given = True
        offered = _Offered(setting.model, http, url, token) if setting.model is not None else None
        self._start(self._given_by_core(setting, offered, report))

    async def close(self) -> None:
        if self._applying is not None:
            self._applying.cancel()
            await asyncio.gather(self._applying, return_exceptions=True)

    def _start(self, applying: Coroutine[Any, Any, None]) -> None:
        if self._applying is not None:
            self._applying.cancel()  # a newer word: the older one is never applied
        self._applying = asyncio.create_task(applying)

    async def _local(self, spec: WakeSpec) -> None:
        built = await self._build(spec, None)
        if not self._given:
            self._apply(built, spec.word, None)

    async def _given_by_core(self, setting: wire.WakeSetting, offered: _Offered | None, report: Report) -> None:
        spec = WakeSpec(setting.word, setting.variants, setting.sensitivity)
        built = await self._build(spec, offered)
        self._apply(built, setting.word, report)

    async def _build(self, spec: WakeSpec, offered: _Offered | None) -> tuple[Listening, WakeWord | None]:
        """What listens for `spec`: the engine of the offered model's format when there is one, else keywords."""
        asked = (spec.word, spec.variants, spec.sensitivity, offered.model.sha256 if offered else None)
        current = self.listening
        if current.asked == asked and current.error is None and current.engine is not WakeEngine.NONE:
            return current, None  # already listening for it as asked: nothing to build
        engines, error = self.engines, None
        engine = engines.models.get(offered.model.format) if engines is not None and offered is not None else None
        if offered is not None and engine is None:
            error = f"this device has no engine for {offered.model.format} models"  # said, even listening for none
        if engines is None:
            return Listening(asked, WakeEngine.NONE, error), None
        if offered is not None:
            if engine is not None:
                try:
                    path = await self._fetch(offered)
                    with_model = replace(spec, model=ModelFile(offered.model.format, path))
                    return Listening(asked, WakeEngine.MODEL), await asyncio.to_thread(engine, with_model)
                except Exception as failure:
                    error = str(failure) or type(failure).__name__
            logger.warning("%s", self._messages("wake-model-failed", error=error))
        try:
            built = await asyncio.to_thread(engines.keywords, spec)
        except Exception as failure:
            why = str(failure) or type(failure).__name__
            logger.warning("%s", self._messages("wake-word-failed", word=spec.word, error=why))
            return Listening(asked, WakeEngine.NONE, error or why), None
        return Listening(asked, WakeEngine.KEYWORDS, error), built

    def _apply(self, built: tuple[Listening, WakeWord | None], word: str, report: Report | None) -> None:
        listening, detector = built
        if listening is not self.listening:  # a new detector, or none
            self._gate.listen_for(detector)
            self.listening = listening
        if report is not None:
            report(wire.wake_word(word, listening.engine, listening.error))

    async def _fetch(self, offered: _Offered) -> Path:
        """The model, from the disk when a checked copy is there, else from the core; checked by size and digest."""
        model = offered.model
        path = self._models / model.sha256
        if path.is_file() and await asyncio.to_thread(_sha256, path) == model.sha256:
            return path
        self._models.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self._models, suffix=".part", delete=False) as part:
            received = Path(part.name)
            try:
                digest = hashlib.sha256()
                headers = {"Authorization": f"Bearer {offered.token}"}
                async with offered.http.stream("GET", f"{offered.url}/{model.sha256}", headers=headers) as response:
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()
