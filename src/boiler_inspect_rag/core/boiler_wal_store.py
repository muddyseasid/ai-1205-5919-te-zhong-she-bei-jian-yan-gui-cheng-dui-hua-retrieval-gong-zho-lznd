"""Shared infrastructure primitives: SQLite WAL connections, atomic JSON writes, and error codes."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any


class BoilerInspectError(Exception):
    """Base domain exception carrying a deterministic diagnostic reason code."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.code,
            "message": self.message,
            "details": self.details,
        }


class SupersedeCycleError(BoilerInspectError):
    """Raised when standard supersession edges form a cycle."""


class IntervalOverlapError(BoilerInspectError):
    """Raised when two active standard versions have overlapping effective intervals."""


class StaleRevisionError(BoilerInspectError):
    """Raised when an optimistic-lock write arrives with an outdated epoch revision."""


class AclViolationError(BoilerInspectError):
    """Raised when a query or citation violates certified trade boundaries."""


class CitationGroundingError(BoilerInspectError):
    """Raised when checklist evidence fails exact span or active-standard verification."""


class ReleasePublishError(BoilerInspectError):
    """Raised when a regulation clause release batch fails the publication gate (strict mode)."""


def resolve_project_root() -> Path:
    """Resolve the repository root directory from this module's path."""
    return Path(__file__).resolve().parents[3]


def default_db_path() -> Path:
    """Resolve the configured SQLite WAL database path from environment or defaults."""
    env_path = os.environ.get("BOILER_RAG_DB_PATH")
    if env_path:
        return Path(env_path)
    cfg = load_defaults_config()
    configured = cfg.get("storage", {}).get("default_db_path", "/app/var/boiler_inspect_rag.db")
    candidate = Path(configured)
    if candidate.parent.exists() or os.access(candidate.parent.parent if candidate.parent != candidate else Path("/"), os.W_OK):
        return candidate
    return resolve_project_root() / "var" / "boiler_inspect_rag.db"


def open_wal_connection(db_path: str | Path, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    """Open a SQLite connection configured with WAL mode, foreign keys, and busy timeout."""
    path = Path(db_path)
    if str(db_path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(path),
        timeout=busy_timeout_ms / 1000.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    return conn


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Atomically write JSON via a sibling temporary file, fsync, and os.replace."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


def compute_canonical_hash(payload: Any) -> str:
    """Return a deterministic SHA-256 hex digest over canonicalized JSON data."""
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_json_resource(relative_path: str) -> dict[str, Any]:
    """Load a UTF-8 JSON resource located relative to the project root."""
    target = resolve_project_root() / relative_path
    with target.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def load_defaults_config() -> dict[str, Any]:
    """Load default ranking, verification, and storage policy settings."""
    return load_json_resource("configs/boiler_rag_defaults.json")


def load_acl_policies() -> dict[str, Any]:
    """Load special equipment inspector trade ACL policy matrix."""
    return load_json_resource("configs/trade_acl_policies.json")


def load_sample_corpus() -> dict[str, Any]:
    """Load the baseline TSG/NB/T standard versions and inspection clauses."""
    return load_json_resource("sample_data/tsg_boiler_clauses.json")
