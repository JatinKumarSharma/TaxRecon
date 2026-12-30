"""Immutable, content-addressed snapshot storage (plan 05 P1-02).

Self-host stores raw uploads under ``<data_dir>/snapshots/<org_id>/<sha256>``.
The hosted edition keeps gzip-compressed bytes in ``snapshots.raw_bytes`` in
Postgres because it has no persistent disk. In both modes the SHA-256 of the
stored content is the snapshot's identity and duplicate uploads are no-ops.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import re
import uuid
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.api.errors import (
    IngestError,
    StorageLimitReachedError,
    UploadTooLargeError,
)
from taxrecon.config import Settings, get_settings
from taxrecon.db.engine import session_scope
from taxrecon.db.models import Org, Snapshot, utcnow

SNAPSHOT_KINDS = ("register", "gstr2b", "gstr1", "gstr3b", "ims")
PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DEFAULT_ORG_ID = "00000000-0000-4000-8000-000000000001"
DEFAULT_ORG_NAME = "Local workspace"
DEFAULT_ORG_SLUG = "local"


def clean_filename(name: str | None, fallback: str = "upload") -> str:
    """Keep only a printable base filename (no path components)."""
    raw = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    raw = "".join(ch for ch in raw if ch.isprintable() and ch != "\x00")[:120]
    return raw if raw and raw not in {".", ".."} else fallback


def validate_snapshot_metadata(kind: str, period: str) -> tuple[str, str]:
    kind_value = kind.strip()
    period_value = period.strip()
    if kind_value not in SNAPSHOT_KINDS:
        raise IngestError(
            f"Unsupported snapshot kind {kind_value!r}",
            details={"kind": kind, "allowed": list(SNAPSHOT_KINDS)},
        )
    if not PERIOD_RE.fullmatch(period_value):
        raise IngestError(
            "Period must use YYYY-MM format (for example 2026-10)",
            details={"period": period},
        )
    return kind_value, period_value


def _format_for(filename: str) -> str:
    suffix = Path(filename).suffix.lower().lstrip(".")
    return suffix or "unknown"


def build_ingest_report(snapshot: Snapshot) -> dict[str, Any]:
    """Storage-stage ingest report; typed parsing fills row counts in P1-03/P1-04."""
    return {
        "filename": snapshot.filename,
        "kind": snapshot.kind,
        "period": snapshot.period,
        "format": _format_for(snapshot.filename),
        "sha256": snapshot.sha256,
        "size_bytes": snapshot.size_bytes,
        "stored_bytes": snapshot.stored_bytes,
        "storage": snapshot.storage,
        "row_count": snapshot.row_count or 0,
        "rows_total": 0,
        "rows_accepted": 0,
        "rows_rejected": 0,
        "errors": [],
        "errors_truncated": False,
        "warnings": [],
        "warnings_truncated": False,
        "rejected_rows": [],
    }


def snapshot_to_dict(snapshot: Snapshot) -> dict[str, Any]:
    uploaded_at = snapshot.uploaded_at
    if uploaded_at.tzinfo is None:
        uploaded_at = uploaded_at.replace(tzinfo=UTC)
    else:
        uploaded_at = uploaded_at.astimezone(UTC)
    return {
        "id": snapshot.id,
        "org_id": snapshot.org_id,
        "kind": snapshot.kind,
        "period": snapshot.period,
        "filename": snapshot.filename,
        "sha256": snapshot.sha256,
        "size_bytes": snapshot.size_bytes,
        "stored_bytes": snapshot.stored_bytes,
        "storage": snapshot.storage,
        "row_count": snapshot.row_count,
        "status": snapshot.status,
        "uploaded_by": snapshot.uploaded_by,
        "uploaded_at": uploaded_at.isoformat(),
    }


@dataclass(frozen=True)
class SnapshotUpload:
    snapshot: dict[str, Any]
    ingest_report: dict[str, Any]
    duplicate: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot": self.snapshot,
            "ingest_report": self.ingest_report,
            "duplicate": self.duplicate,
        }


class SnapshotStore:
    """Store immutable uploads and enforce per-file and per-org byte caps."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: Settings | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings or get_settings()

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._session_factory

    @property
    def settings(self) -> Settings:
        return self._settings

    @property
    def max_upload_bytes(self) -> int:
        return self._settings.max_upload_bytes

    @property
    def upload_limit_mb(self) -> int:
        return self._settings.upload_limit_mb

    @property
    def storage_mode(self) -> str:
        return "db" if self._settings.edition == "hosted" else "fs"

    @property
    def data_dir(self) -> Path:
        return Path(self._settings.data_dir).resolve()

    def ensure_default_org(self) -> str:
        """Return the single local workspace used until accounts arrive in P6a."""
        try:
            with session_scope(self._session_factory) as session:
                if session.get(Org, DEFAULT_ORG_ID) is None:
                    session.add(
                        Org(
                            id=DEFAULT_ORG_ID,
                            name=DEFAULT_ORG_NAME,
                            slug=DEFAULT_ORG_SLUG,
                            kind="customer",
                        )
                    )
            return DEFAULT_ORG_ID
        except IntegrityError:
            with self._session_factory() as session:
                if session.get(Org, DEFAULT_ORG_ID) is not None:
                    return DEFAULT_ORG_ID
            raise

    def upload(
        self,
        *,
        org_id: str,
        kind: str,
        period: str,
        filename: str,
        content: bytes,
        uploaded_by: str | None = None,
    ) -> SnapshotUpload:
        kind_value, period_value = validate_snapshot_metadata(kind, period)
        if not content:
            raise IngestError("Uploaded file is empty")
        size_bytes = len(content)
        max_upload_bytes = self._settings.max_upload_bytes
        if size_bytes > max_upload_bytes:
            raise UploadTooLargeError(
                f"File is larger than the {self._settings.upload_limit_mb} MB limit",
                details={
                    "limit_bytes": max_upload_bytes,
                    "limit_mb": self._settings.upload_limit_mb,
                    "size_bytes": size_bytes,
                },
            )

        filename_value = clean_filename(filename)
        digest = hashlib.sha256(content).hexdigest()
        storage = self.storage_mode
        compressed: bytes | None = None
        if storage == "db":
            compressed = gzip.compress(content, mtime=0)
            stored_bytes = len(compressed)
        else:
            stored_bytes = size_bytes

        try:
            with session_scope(self._session_factory) as session:
                org = session.get(Org, org_id)
                if org is None:
                    raise IngestError(
                        f"Organisation {org_id!r} does not exist",
                        details={"org_id": org_id},
                    )
                # Serialize per-org cap checks on Postgres; SQLite serializes writers.
                session.execute(select(Org.id).where(Org.id == org_id).with_for_update())
                existing = self._find_duplicate(session, org_id, kind_value, period_value, digest)
                if existing is not None:
                    return self._existing_upload(existing)

                used_bytes = int(
                    session.scalar(
                        select(func.coalesce(func.sum(Snapshot.stored_bytes), 0)).where(
                            Snapshot.org_id == org_id
                        )
                    )
                    or 0
                )
                storage_limit = self._settings.max_storage_bytes
                if storage_limit is not None and used_bytes + stored_bytes > storage_limit:
                    raise StorageLimitReachedError(
                        f"Organisation snapshot storage limit of "
                        f"{self._settings.storage_limit_mb} MB reached",
                        details={
                            "limit_bytes": storage_limit,
                            "limit_mb": self._settings.storage_limit_mb,
                            "used_bytes": used_bytes,
                            "incoming_bytes": stored_bytes,
                        },
                    )

                storage_path: str | None = None
                if storage == "fs":
                    storage_path = self._write_fs(org_id, digest, content)

                snapshot = Snapshot(
                    id=str(uuid.uuid4()),
                    org_id=org_id,
                    kind=kind_value,
                    period=period_value,
                    filename=filename_value,
                    sha256=digest,
                    size_bytes=size_bytes,
                    storage=storage,
                    storage_path=storage_path,
                    raw_bytes=compressed,
                    stored_bytes=stored_bytes,
                    row_count=0,
                    status="parsed",
                    report_json=None,
                    uploaded_by=uploaded_by,
                    uploaded_at=utcnow(),
                )
                report = build_ingest_report(snapshot)
                snapshot.report_json = report
                session.add(snapshot)
                payload = SnapshotUpload(
                    snapshot=snapshot_to_dict(snapshot),
                    ingest_report=report,
                    duplicate=False,
                )
        except IntegrityError:
            # A parallel duplicate may have landed first; return that immutable row.
            with self._session_factory() as session:
                existing = self._find_duplicate(session, org_id, kind_value, period_value, digest)
                if existing is not None:
                    return self._existing_upload(existing)
            raise

        return payload

    def load_content(self, snapshot: Snapshot) -> bytes:
        """Return the original uploaded bytes for a snapshot row."""
        if snapshot.storage == "db":
            if snapshot.raw_bytes is None:
                raise ValueError("Snapshot has no stored bytes")
            return gzip.decompress(snapshot.raw_bytes)
        if snapshot.storage == "fs":
            if not snapshot.storage_path:
                raise ValueError("Snapshot has no filesystem path")
            root = self.data_dir
            path = (root / snapshot.storage_path).resolve()
            if root not in path.parents:
                raise ValueError("Snapshot storage path escapes the data directory")
            return path.read_bytes()
        raise ValueError(f"Unknown snapshot storage mode {snapshot.storage!r}")

    def _find_duplicate(
        self,
        session: Session,
        org_id: str,
        kind: str,
        period: str,
        digest: str,
    ) -> Snapshot | None:
        return session.scalar(
            select(Snapshot).where(
                Snapshot.org_id == org_id,
                Snapshot.kind == kind,
                Snapshot.period == period,
                Snapshot.sha256 == digest,
            )
        )

    @staticmethod
    def _existing_upload(snapshot: Snapshot) -> SnapshotUpload:
        report = (
            dict(snapshot.report_json)
            if snapshot.report_json is not None
            else build_ingest_report(snapshot)
        )
        return SnapshotUpload(
            snapshot=snapshot_to_dict(snapshot),
            ingest_report=report,
            duplicate=True,
        )

    def _write_fs(self, org_id: str, digest: str, content: bytes) -> str:
        org_segment = _safe_segment(org_id, "org id")
        data_root = self.data_dir
        snapshots_root = (data_root / "snapshots").resolve()
        org_dir = (snapshots_root / org_segment).resolve()
        if snapshots_root not in org_dir.parents:
            raise ValueError("Snapshot storage path escapes the data directory")
        org_dir.mkdir(parents=True, exist_ok=True)
        target = org_dir / digest
        if target.exists():
            existing = target.read_bytes()
            if hashlib.sha256(existing).hexdigest() != digest:
                raise RuntimeError("Stored snapshot file does not match its content hash")
        else:
            temp_path = org_dir / f".{digest}.{uuid.uuid4().hex}.tmp"
            try:
                with temp_path.open("wb") as handle:
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_path, target)
            finally:
                if temp_path.exists():
                    temp_path.unlink()
        return (Path("snapshots") / org_segment / digest).as_posix()


def _safe_segment(value: str, label: str) -> str:
    if not value or value in {".", ".."} or any(char in value for char in ("/", "\\", "\x00")):
        raise ValueError(f"Invalid {label} for snapshot storage path")
    return value
