"""Files the detector tests read and do not ship, downloaded once into the SDK's cache and checked by their SHA-256:
livekit-wakeword's own model of "Hey LiveKit" and its recordings (https://github.com/livekit/livekit-wakeword,
Apache-2.0). The keyword spotting model is the SDK's default one, downloaded the way a satellite does."""

import hashlib
from pathlib import Path

import httpx

from nestor_satellite.wake import cache_dir

LIVEKIT = "https://raw.githubusercontent.com/livekit/livekit-wakeword/cf3d3542ea6c536da6b3a944d8b7f888755fd76d"
HEY_LIVEKIT = ("models/hey_livekit.onnx", "6ca579367f62792a5e6d981a10751e6deedd7b2f7a00b08342b7fcd9bb867231")
SAID = ("client/python/tests/fixtures/positive.wav", "d39898b5418fca23939c5ab753ec009fe8fc76e4f0b68de499bac2ce710324e0")
NOT_SAID = ("client/python/tests/fixtures/negative.wav",
            "ec90c9abd2c357d3fce2b7a1e6ea3d58e78893a45d951369b08992ea3e37144d")  # fmt: skip


def fetched(file: tuple[str, str]) -> Path:
    path, sha256 = file
    kept = cache_dir() / "tests" / sha256
    if not kept.is_file():
        content = httpx.get(f"{LIVEKIT}/{path}", follow_redirects=True, timeout=60).raise_for_status().content
        assert hashlib.sha256(content).hexdigest() == sha256, f"{path} changed"
        kept.parent.mkdir(parents=True, exist_ok=True)
        part = kept.with_suffix(f".{id(content)}")
        part.write_bytes(content)
        part.replace(kept)
    return kept
