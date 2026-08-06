"""Crash-tolerant, per-Session Console conversation transcripts."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from threading import Lock
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

from fleetops.application.ports.redaction import Redactor


class SessionTranscript:
    """Append observable Console and model boundaries to one JSONL file."""

    def __init__(
        self,
        root: Path,
        *,
        environment_id: str,
        debug: bool,
        redactor: Redactor,
    ) -> None:
        safe_environment = re.sub(r"[^A-Za-z0-9_.-]+", "_", environment_id)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        root = root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / (
            f"{timestamp}_{safe_environment}_{uuid4().hex[:12]}.jsonl"
        )
        self._stream = self.path.open(
            "x",
            encoding="utf-8",
            newline="\n",
            buffering=1,
        )
        self._lock = Lock()
        self._sequence = 0
        self._closed = False
        self._write_error: str | None = None
        self._redactor = redactor
        self.record(
            "transcript_started",
            {
                "schema_version": 1,
                "environment_id": environment_id,
                "debug": debug,
                "reasoning_scope": (
                    "provider-exposed reasoning only; hidden reasoning is unavailable"
                ),
            },
        )

    @property
    def write_error(self) -> str | None:
        return self._write_error

    def record(self, event: str, data: Mapping[str, object] | None = None) -> None:
        if self._closed or self._write_error is not None:
            return
        try:
            with self._lock:
                self._sequence += 1
                value = {
                    "sequence": self._sequence,
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "event": self._redactor.redact(event),
                    "data": self._redact(dict(data or {})),
                }
                self._stream.write(
                    json.dumps(value, ensure_ascii=False, default=str) + "\n"
                )
                self._stream.flush()
        except Exception as exc:
            self._write_error = f"{type(exc).__name__}: {exc}"

    def _redact(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._redactor.redact(value)
        if value is None or isinstance(value, (bool, int, float)):
            return value
        if isinstance(value, Mapping):
            return {
                str(key): self._redact(item)
                for key, item in value.items()
            }
        if isinstance(value, Sequence) and not isinstance(
            value, (str, bytes, bytearray)
        ):
            return [self._redact(item) for item in value]
        return self._redactor.redact(str(value))

    async def observe_session_run(self, snapshot: Mapping[str, object]) -> None:
        self.record("session_run_snapshot", snapshot)

    def finish(self, status: str, *, error: str | None = None) -> None:
        if self._closed:
            return
        self.record(
            "transcript_finished",
            {"status": status, "error": error},
        )
        with self._lock:
            try:
                self._stream.close()
            except Exception as exc:
                if self._write_error is None:
                    self._write_error = f"{type(exc).__name__}: {exc}"
            finally:
                self._closed = True
