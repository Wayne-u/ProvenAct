from __future__ import annotations

import asyncio
import codecs
import time
from collections.abc import Awaitable, Callable

from ..tools.artifacts import RunToolLog


ShellProgressSink = Callable[[str, str], Awaitable[None]]


class ShellOutputCapture:
    def __init__(
        self,
        run_id: str,
        call_id: str,
        *,
        progress_sink: ShellProgressSink | None = None,
        interval_seconds: float = 0.25,
        preview_chars: int = 8_000,
    ) -> None:
        self.log = RunToolLog(run_id, call_id)
        self.progress_sink = progress_sink
        self.interval_seconds = interval_seconds
        self.preview_chars = preview_chars
        self._decoders = {
            "stdout": codecs.getincrementaldecoder("utf-8")(errors="replace"),
            "stderr": codecs.getincrementaldecoder("utf-8")(errors="replace"),
        }
        self._pending = {"stdout": "", "stderr": ""}
        self._last_emit = time.monotonic()
        self._lock = asyncio.Lock()

    @property
    def artifact_path(self) -> str:
        return self.log.artifact_path

    async def write(self, channel: str, chunk: bytes) -> None:
        await self.log.write(channel, chunk)
        if not self.progress_sink:
            return
        async with self._lock:
            text = self._decoders[channel].decode(chunk)
            self._pending[channel] = (self._pending[channel] + text)[-self.preview_chars :]
            if time.monotonic() - self._last_emit >= self.interval_seconds:
                await self._emit_locked()

    async def _emit_locked(self) -> None:
        if not self.progress_sink:
            return
        pending = self._pending
        self._pending = {"stdout": "", "stderr": ""}
        self._last_emit = time.monotonic()
        for channel in ("stdout", "stderr"):
            if pending[channel]:
                await self.progress_sink(channel, pending[channel])

    async def close(self) -> None:
        try:
            if self.progress_sink:
                async with self._lock:
                    for channel, decoder in self._decoders.items():
                        self._pending[channel] += decoder.decode(b"", final=True)
                    await self._emit_locked()
        finally:
            self.log.close()

    async def __aenter__(self) -> "ShellOutputCapture":
        return self

    async def __aexit__(self, _type, _value, _traceback) -> None:
        await self.close()
