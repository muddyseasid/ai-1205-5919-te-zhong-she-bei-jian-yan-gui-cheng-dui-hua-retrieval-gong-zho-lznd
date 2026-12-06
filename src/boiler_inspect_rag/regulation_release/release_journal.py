"""Append-only release event journal and atomic JSON ledger export (stdlib only)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from boiler_inspect_rag.core import atomic_write_json


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ReleaseJournal:
    """JSONL append-only audit trail for release attempts and generation switches."""

    def __init__(self, journal_path: str | Path | None = None) -> None:
        self._path = Path(journal_path) if journal_path is not None else None
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def path(self) -> Path | None:
        return self._path

    def record(self, event: dict[str, Any]) -> dict[str, Any]:
        payload = {"recorded_at": utc_now_iso(), **event}
        if self._path is not None:
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
        return payload

    def read_events(self) -> list[dict[str, Any]]:
        if self._path is None or not self._path.exists():
            return []
        events: list[dict[str, Any]] = []
        with self._path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    events.append(json.loads(line))
        return events

    def export_ledger(self, target_path: str | Path, ledger: dict[str, Any]) -> Path:
        """Atomically write the full release ledger (versions, attempts, events)."""
        return atomic_write_json(target_path, ledger)
