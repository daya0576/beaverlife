"""SQLite and filesystem persistence for L0, L1, extension runs, and View directories."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager, nullcontext
import ctypes
from dataclasses import dataclass
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Any

from beaverlife.core.activity import day_filter
from beaverlife.core.models import (
    L0Record,
    Message,
    Primitive,
    PrimitiveType,
    SOURCE_RE,
    VALID_PRIMITIVE_TYPES,
    ValidationError,
    primitive_from_row,
    primitive_payload,
    utc_now_iso,
)


_DARWIN_CLONEFILE: Any = None
if sys.platform == "darwin":
    try:
        _libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        _fn = _libc.clonefile
        _fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        _fn.restype = ctypes.c_int
        _DARWIN_CLONEFILE = _fn
    except Exception:
        _DARWIN_CLONEFILE = None


def _clone_or_copy_atomic(src: Path, dest: Path) -> None:
    tmp_path = dest.parent / f".blob-{os.getpid()}-{os.urandom(4).hex()}.tmp"
    try:
        if _DARWIN_CLONEFILE is not None:
            rc = _DARWIN_CLONEFILE(os.fsencode(src), os.fsencode(tmp_path), 0)
            if rc == 0:
                os.replace(tmp_path, dest)
                return
        shutil.copyfile(src, tmp_path)
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


@dataclass(slots=True)
class SourceStateRow:
    source: str
    extension_name: str
    extension_version: str
    state: str
    category: str
    data: dict[str, Any]
    failed_from_state: str | None = None
    error_stage: str | None = None
    error_version: str | None = None
    error_reason: str | None = None
    error_sample: dict[str, Any] | None = None
    updated_at: str = ""


@dataclass(slots=True)
class PipelineRow:
    pipeline_id: str
    source: str
    title: str
    extension_name: str
    extension_version: str
    state: str
    category: str
    data: dict[str, Any]
    l0_refs: list[str]
    failed_from_state: str | None = None
    error_stage: str | None = None
    error_version: str | None = None
    error_reason: str | None = None
    error_sample: dict[str, Any] | None = None
    created_at: str = ""
    updated_at: str = ""


class Store:
    """Unified L0 + L1 persistence and isolated View directory allocator (ADR-0002, ADR-0006)."""

    def __init__(self, home: Path, *, read_only: bool = False) -> None:
        self.read_only = read_only
        self.home = home.expanduser().resolve()
        self.l0_blobs_dir = self.home / "l0" / "blobs"
        self.views_root = self.home / "views"
        self.cache_blobs_dir = self.home / "cache" / "blobs"
        self.staging_dir = self.home / "cache" / "staging"
        self.db_path = self.home / "core.db"
        if read_only:
            self._conn = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True)
            self._conn.row_factory = sqlite3.Row
            self._in_tx = False
            return

        self.l0_blobs_dir.mkdir(parents=True, exist_ok=True)
        self.views_root.mkdir(parents=True, exist_ok=True)
        self.cache_blobs_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)

        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._in_tx = False
        self._init_schema()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        if self._in_tx:
            yield
            return
        self._in_tx = True
        try:
            with self._conn:
                yield
        finally:
            self._in_tx = False

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS l0_records (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    ref TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    blob_relpath TEXT,
                    external_uri TEXT,
                    filename TEXT,
                    mime_type TEXT,
                    size_bytes INTEGER,
                    metadata_json TEXT NOT NULL,
                    UNIQUE(source, fingerprint)
                );
                CREATE INDEX IF NOT EXISTS idx_l0_source ON l0_records(source, seq);

                CREATE TABLE IF NOT EXISTS l1_primitives (
                    id TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    time TEXT,
                    thread TEXT,
                    payload_json TEXT NOT NULL,
                    provenance_json TEXT NOT NULL,
                    metadata_json TEXT NOT NULL,
                    extension_name TEXT NOT NULL,
                    extension_version TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_l1_source ON l1_primitives(source);
                CREATE INDEX IF NOT EXISTS idx_l1_type ON l1_primitives(type);
                CREATE INDEX IF NOT EXISTS idx_l1_time ON l1_primitives(time);
                CREATE INDEX IF NOT EXISTS idx_l1_thread ON l1_primitives(source, thread, time);
                CREATE INDEX IF NOT EXISTS idx_l1_ext ON l1_primitives(extension_name, extension_version);

                CREATE TABLE IF NOT EXISTS extension_runs (
                    extension_name TEXT PRIMARY KEY,
                    version TEXT NOT NULL,
                    last_run_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS processed_l0_runs (
                    extension_name TEXT NOT NULL,
                    l0_ref TEXT NOT NULL,
                    version TEXT NOT NULL,
                    processed_at TEXT NOT NULL,
                    PRIMARY KEY (extension_name, l0_ref)
                );

                CREATE TABLE IF NOT EXISTS reference_checkpoints (
                    ref TEXT PRIMARY KEY REFERENCES l0_records(ref),
                    state_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS source_states (
                    source TEXT PRIMARY KEY,
                    extension_name TEXT NOT NULL,
                    extension_version TEXT NOT NULL,
                    state TEXT NOT NULL,
                    category TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    failed_from_state TEXT,
                    error_stage TEXT,
                    error_version TEXT,
                    error_reason TEXT,
                    error_sample_json TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ingestion_pipelines (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    pipeline_id TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    title TEXT NOT NULL,
                    extension_name TEXT NOT NULL,
                    extension_version TEXT NOT NULL,
                    state TEXT NOT NULL,
                    category TEXT NOT NULL,
                    data_json TEXT NOT NULL,
                    l0_refs_json TEXT NOT NULL DEFAULT '[]',
                    failed_from_state TEXT,
                    error_stage TEXT,
                    error_version TEXT,
                    error_reason TEXT,
                    error_sample_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_pipelines_source ON ingestion_pipelines(source, seq DESC);
                """
            )

    # --- L0 Raw (append-only) ---

    def _row_to_l0(self, row: sqlite3.Row) -> L0Record:
        return L0Record(
            ref=row["ref"],
            source=row["source"],
            captured_at=row["captured_at"],
            fingerprint=row["fingerprint"],
            blob_relpath=row["blob_relpath"],
            external_uri=row["external_uri"],
            filename=row["filename"],
            mime_type=row["mime_type"],
            size_bytes=row["size_bytes"],
            metadata=json.loads(row["metadata_json"]),
        )

    def get_l0_by_fingerprint(self, source: str, fingerprint: str) -> L0Record | None:
        row = self._conn.execute(
            "SELECT * FROM l0_records WHERE source = ? AND fingerprint = ?",
            (source, fingerprint),
        ).fetchone()
        return self._row_to_l0(row) if row else None

    def get_l0(self, ref: str) -> L0Record | None:
        row = self._conn.execute("SELECT * FROM l0_records WHERE ref = ?", (ref,)).fetchone()
        return self._row_to_l0(row) if row else None

    def list_l0(self, source: str | None = None) -> list[L0Record]:
        if source is not None:
            rows = self._conn.execute(
                "SELECT * FROM l0_records WHERE source = ? ORDER BY seq ASC",
                (source,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM l0_records ORDER BY seq ASC").fetchall()
        return [self._row_to_l0(r) for r in rows]

    def count_l0(self, source: str | None = None) -> int:
        if source is not None:
            row = self._conn.execute("SELECT COUNT(*) FROM l0_records WHERE source = ?", (source,)).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) FROM l0_records").fetchone()
        return int(row[0])

    def count_references(self) -> int:
        return self._conn.execute("SELECT COUNT(*) FROM l0_records WHERE external_uri IS NOT NULL").fetchone()[0]

    def sum_l0_bytes(self, source: str | None = None) -> int:
        if source is not None:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) FROM l0_records WHERE source = ?",
                (source,),
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COALESCE(SUM(size_bytes), 0) FROM l0_records").fetchone()
        return int(row[0])

    def processed_archives(self, source: str) -> dict[str, sqlite3.Row]:
        """Use the same successful imports as Data Flow, including prior transform versions."""
        rows = self._conn.execute(
            """
            SELECT ref, COALESCE(json_extract(metadata_json, '$.archive_kind'), '') AS kind,
                   size_bytes, captured_at, external_uri IS NOT NULL AS is_reference
            FROM l0_records
            WHERE source = ? AND ref IN (SELECT l0_ref FROM processed_l0_runs)
            """,
            (source,),
        )
        return {row["ref"]: row for row in rows}

    def connection_counts(self, source: str, groups: list[set[str]], *, day: str | None = None) -> list[dict[str, int]]:
        """Count each record once per connection, even if multiple snapshots contributed."""
        owners: dict[str, set[int]] = {}
        for i, refs in enumerate(groups):
            for ref in refs:
                owners.setdefault(ref, set()).add(i)
        counts: list[dict[str, int]] = [{} for _ in groups]
        clauses, args = day_filter(day) if day is not None else ([], [])
        clauses.append("source = ?")
        args.append(source)
        index = "INDEXED BY idx_l1_time" if day is not None else ""
        for kind, provenance, count in self._conn.execute(
            f"SELECT type, provenance_json, COUNT(*) FROM l1_primitives {index} "
            f"WHERE {' AND '.join(clauses)} GROUP BY type, provenance_json", args,
        ):
            for i in {i for ref in json.loads(provenance) for i in owners.get(ref, ())}:
                counts[i][kind] = counts[i].get(kind, 0) + count
        return counts

    def archive_summary(self, source: str) -> list[dict[str, Any]]:
        """Summarize successfully processed archives once, regardless of run count."""
        rows = self._conn.execute(
            """
            SELECT json_extract(metadata_json, '$.archive_kind') AS kind,
                   COUNT(*) AS count, COALESCE(SUM(size_bytes), 0) AS bytes,
                   MAX(captured_at) AS latest
            FROM l0_records
            WHERE source = ? AND ref IN (SELECT l0_ref FROM processed_l0_runs)
            GROUP BY kind ORDER BY MIN(seq)
            """,
            (source,),
        )
        return [dict(row) for row in rows]

    def l0_blob_path(self, record: L0Record) -> Path | None:
        if not record.blob_relpath:
            return None
        return self.l0_blobs_dir / record.blob_relpath

    def _make_unique_l0_ref(self, source: str, fingerprint: str) -> str:
        for width in (16, 24, 32, 64):
            candidate = f"l0:{source}:{fingerprint[:width]}"
            existing = self.get_l0(candidate)
            if existing is None or existing.fingerprint == fingerprint:
                return candidate
        raise ValidationError("Unable to allocate unique L0 ref")

    def put_l0_file(
        self,
        source: str,
        file_path: Path | str,
        *,
        mime_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[L0Record, bool]:
        path = Path(file_path).expanduser().resolve()
        if not path.is_file():
            raise ValidationError(f"L0 input file does not exist: {path}")

        with path.open("rb") as handle:
            fingerprint = hashlib.file_digest(handle, "sha256").hexdigest()

        existing = self.get_l0_by_fingerprint(source, fingerprint)
        if existing is not None:
            return existing, False

        relpath = f"{fingerprint[:2]}/{fingerprint}"
        dest = self.l0_blobs_dir / relpath
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            _clone_or_copy_atomic(path, dest)

        guessed_mime = mime_type or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        record = L0Record(
            ref=self._make_unique_l0_ref(source, fingerprint),
            source=source,
            captured_at=utc_now_iso(),
            fingerprint=fingerprint,
            blob_relpath=relpath,
            filename=path.name,
            mime_type=guessed_mime,
            size_bytes=dest.stat().st_size,
            metadata=dict(metadata or {}),
        )
        self._insert_l0(record)
        return record, True

    def put_l0_bytes(
        self,
        source: str,
        data: bytes,
        *,
        identity_key: str | None = None,
        filename: str | None = None,
        mime_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[L0Record, bool]:
        digest = hashlib.sha256(data).hexdigest()
        fingerprint = digest
        if identity_key is not None:
            # Keep distinct provenance for identical bytes from different inputs.
            identity = (metadata or {}).get(identity_key)
            if not isinstance(identity, str) or not identity:
                raise ValidationError("Missing L0 identity metadata")
            # Reuse an existing unscoped archive from before the source used identities.
            legacy = self.get_l0_by_fingerprint(source, digest)
            if legacy is not None and legacy.metadata.get(identity_key) == identity:
                return legacy, False
            scope = json.dumps([identity_key, identity, digest], separators=(",", ":"))
            fingerprint = hashlib.sha256(scope.encode()).hexdigest()
        existing = self.get_l0_by_fingerprint(source, fingerprint)
        if existing is not None:
            return existing, False

        relpath = f"{digest[:2]}/{digest}"
        dest = self.l0_blobs_dir / relpath
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            dest.write_bytes(data)

        guessed_mime = mime_type or (mimetypes.guess_type(filename)[0] if filename else None) or "application/octet-stream"
        record = L0Record(
            ref=self._make_unique_l0_ref(source, fingerprint),
            source=source,
            captured_at=utc_now_iso(),
            fingerprint=fingerprint,
            blob_relpath=relpath,
            filename=filename,
            mime_type=guessed_mime,
            size_bytes=len(data),
            metadata=dict(metadata or {}),
        )
        self._insert_l0(record)
        return record, True

    def put_l0_external(
        self,
        source: str,
        external_uri: str,
        fingerprint: str,
        *,
        filename: str | None = None,
        mime_type: str | None = None,
        size_bytes: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[L0Record, bool]:
        existing = self.get_l0_by_fingerprint(source, fingerprint)
        if existing is not None:
            return existing, False

        record = L0Record(
            ref=self._make_unique_l0_ref(source, fingerprint),
            source=source,
            captured_at=utc_now_iso(),
            fingerprint=fingerprint,
            external_uri=external_uri,
            filename=filename,
            mime_type=mime_type,
            size_bytes=size_bytes,
            metadata=dict(metadata or {}),
        )
        self._insert_l0(record)
        return record, True

    def _insert_l0(self, record: L0Record) -> None:
        record.validate()
        with nullcontext() if self._in_tx else self._conn:
            self._conn.execute(
                """
                INSERT INTO l0_records (
                    ref, source, captured_at, fingerprint, blob_relpath,
                    external_uri, filename, mime_type, size_bytes, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.ref,
                    record.source,
                    record.captured_at,
                    record.fingerprint,
                    record.blob_relpath,
                    record.external_uri,
                    record.filename,
                    record.mime_type,
                    record.size_bytes,
                    json.dumps(record.metadata, ensure_ascii=False),
                ),
            )

    # --- L1 Normalized (deterministic upsert + rebuildable) ---

    def _row_to_l1(self, row: sqlite3.Row, *, validate: bool = False) -> Primitive:
        return primitive_from_row(
            id=row["id"],
            type_name=row["type"],
            source=row["source"],
            time=row["time"],
            payload=json.loads(row["payload_json"]),
            provenance_refs=json.loads(row["provenance_json"]),
            metadata=json.loads(row["metadata_json"]),
            validate=validate,
        )

    def put_l1(self, item: Primitive, *, extension_name: str, extension_version: str) -> None:
        self.put_l1_batch([item], extension_name=extension_name, extension_version=extension_version)

    def put_l1_batch(
        self,
        items: Iterable[Primitive],
        *,
        extension_name: str,
        extension_version: str,
        chunk_size: int = 2000,
        keep_first_message: bool = False,
    ) -> None:
        sql = """
            INSERT INTO l1_primitives (
                id, type, source, time, thread, payload_json, provenance_json,
                metadata_json, extension_name, extension_version, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                type = excluded.type,
                source = excluded.source,
                time = excluded.time,
                thread = excluded.thread,
                payload_json = excluded.payload_json,
                provenance_json = excluded.provenance_json,
                metadata_json = excluded.metadata_json,
                extension_name = excluded.extension_name,
                extension_version = excluded.extension_version,
                updated_at = excluded.updated_at
        """
        has_any_existing = int(self._conn.execute("SELECT EXISTS(SELECT 1 FROM l1_primitives LIMIT 1)").fetchone()[0]) == 1
        now = utc_now_iso()

        def flush_chunk(chunk: list[Primitive]) -> None:
            if not chunk:
                return
            deduped: dict[str, tuple[Primitive, list[str]]] = {}
            for it in chunk:
                prev = deduped.get(it.id)
                if prev is None:
                    refs: list[str] = []
                    for r in it.provenance_refs:
                        if r not in refs:
                            refs.append(r)
                    deduped[it.id] = (it, refs)
                else:
                    first, refs = prev
                    for r in it.provenance_refs:
                        if r not in refs:
                            refs.append(r)
                    if not keep_first_message or not isinstance(first, Message):
                        deduped[it.id] = (it, refs)

            existing_prov: dict[str, list[str]] = {}
            if has_any_existing:
                keys = list(deduped.keys())
                for start in range(0, len(keys), 500):
                    sub = keys[start : start + 500]
                    placeholders = ",".join("?" for _ in sub)
                    for row in self._conn.execute(
                        f"SELECT id, provenance_json FROM l1_primitives WHERE id IN ({placeholders})",
                        sub,
                    ):
                        existing_prov[str(row["id"])] = json.loads(row["provenance_json"])

            rows_to_write: list[tuple[Any, ...]] = []
            provenance_only = []
            for item_id, (it, batch_refs) in deduped.items():
                merged_refs: list[str] = []
                for ref in existing_prov.get(item_id, ()):
                    if ref not in merged_refs:
                        merged_refs.append(ref)
                for ref in batch_refs:
                    if ref not in merged_refs:
                        merged_refs.append(ref)
                if keep_first_message and isinstance(it, Message) and item_id in existing_prov:
                    if merged_refs != existing_prov[item_id]:
                        provenance_only.append((json.dumps(merged_refs), item_id))
                    continue
                thread = it.thread if isinstance(it, Message) else None
                rows_to_write.append(
                    (
                        it.id,
                        it.type,
                        it.source,
                        it.time,
                        thread,
                        json.dumps(primitive_payload(it), ensure_ascii=False),
                        json.dumps(merged_refs, ensure_ascii=False),
                        json.dumps(it.metadata, ensure_ascii=False),
                        extension_name,
                        extension_version,
                        now,
                    )
                )

            def write():
                self._conn.executemany(sql, rows_to_write)
                if provenance_only:
                    self._conn.executemany(
                        "UPDATE l1_primitives SET provenance_json=? WHERE id=?", provenance_only,
                    )

            if self._in_tx:
                write()
            else:
                with self._conn:
                    write()

        buf: list[Primitive] = []
        for item in items:
            buf.append(item)
            if len(buf) >= chunk_size:
                flush_chunk(buf)
                has_any_existing = True
                buf.clear()
        if buf:
            flush_chunk(buf)

    def get_l1(self, id: str) -> Primitive | None:
        row = self._conn.execute("SELECT * FROM l1_primitives WHERE id = ?", (id,)).fetchone()
        return self._row_to_l1(row) if row else None

    def iter_l1(
        self,
        *,
        type_filter: PrimitiveType | None = None,
        source: str | None = None,
        ordered: bool = True,
    ) -> Iterator[Primitive]:
        clauses: list[str] = []
        params: list[Any] = []
        if type_filter is not None:
            if type_filter not in VALID_PRIMITIVE_TYPES:
                raise ValidationError(f"Invalid primitive type filter: {type_filter!r}")
            clauses.append("type = ?")
            params.append(type_filter)
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        sql = "SELECT * FROM l1_primitives"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        if ordered:
            sql += " ORDER BY COALESCE(time, ''), id"
        cursor = self._conn.execute(sql, params)
        for row in cursor:
            yield self._row_to_l1(row)

    def list_thread_messages(self, source: str, thread: str) -> list[Message]:
        rows = self._conn.execute(
            """
            SELECT * FROM l1_primitives
            WHERE type = 'Message' AND source = ? AND thread = ?
            ORDER BY time ASC, id ASC
            """,
            (source, thread),
        ).fetchall()
        return [self._row_to_l1(r) for r in rows]  # type: ignore[misc]

    def count_l1(self, source: str | None = None) -> int:
        if source is not None:
            row = self._conn.execute("SELECT COUNT(*) FROM l1_primitives WHERE source = ?", (source,)).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) FROM l1_primitives").fetchone()
        return int(row[0])

    def count_l1_by_source(self) -> dict[str, dict[str, int]]:
        counts: dict[str, dict[str, int]] = {}
        for source, kind, count in self._conn.execute(
            "SELECT source, type, COUNT(*) FROM l1_primitives GROUP BY source, type"
        ):
            counts.setdefault(source, {})[kind] = count
        return counts

    def count_l1_by_type(self, source: str | None = None) -> dict[str, int]:
        if source is not None:
            rows = self._conn.execute(
                "SELECT type, COUNT(*) AS cnt FROM l1_primitives WHERE source = ? GROUP BY type",
                (source,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT type, COUNT(*) AS cnt FROM l1_primitives GROUP BY type"
            ).fetchall()
        return {str(r["type"]): int(r["cnt"]) for r in rows}

    def reference_checkpoint(self, ref: str) -> dict[str, Any]:
        row = self._conn.execute("SELECT state_json FROM reference_checkpoints WHERE ref = ?", (ref,)).fetchone()
        return json.loads(row[0]) if row else {}

    def save_reference_checkpoint(self, ref: str, state: dict[str, Any]) -> None:
        # Called inside the same transaction as the normalized records.
        self._conn.execute(
            "INSERT OR REPLACE INTO reference_checkpoints VALUES (?, ?)",
            (ref, json.dumps(state, separators=(",", ":"))),
        )

    def reset_transform(self, extension_name: str, source: str) -> None:
        # A mutable source may no longer contain everything previously imported.
        # Re-read and merge instead of deleting the only copy of those records.
        if not self._conn.execute(
            "SELECT 1 FROM l0_records WHERE source=? AND external_uri IS NOT NULL LIMIT 1", (source,)
        ).fetchone():
            self.delete_l1_by_extension(extension_name)
            return
        self._conn.execute("DELETE FROM processed_l0_runs WHERE extension_name=?", (extension_name,))
        self._conn.execute(
            "DELETE FROM reference_checkpoints WHERE ref IN (SELECT ref FROM l0_records WHERE source=?)",
            (source,),
        )

    def delete_l1_by_extension(self, extension_name: str) -> int:
        if self._in_tx:
            self._conn.execute(
                "DELETE FROM processed_l0_runs WHERE extension_name = ?",
                (extension_name,),
            )
            cur = self._conn.execute(
                "DELETE FROM l1_primitives WHERE extension_name = ?",
                (extension_name,),
            )
            return cur.rowcount
        with self._conn:
            self._conn.execute(
                "DELETE FROM processed_l0_runs WHERE extension_name = ?",
                (extension_name,),
            )
            cur = self._conn.execute(
                "DELETE FROM l1_primitives WHERE extension_name = ?",
                (extension_name,),
            )
            return cur.rowcount

    def is_l0_processed(self, extension_name: str, l0_ref: str, version: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM processed_l0_runs WHERE extension_name = ? AND l0_ref = ? AND version = ?",
            (extension_name, l0_ref, version),
        ).fetchone()
        return row is not None

    def mark_l0_processed(self, extension_name: str, l0_ref: str, version: str) -> None:
        sql = """
            INSERT INTO processed_l0_runs (extension_name, l0_ref, version, processed_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(extension_name, l0_ref) DO UPDATE SET
                version = excluded.version,
                processed_at = excluded.processed_at
        """
        params = (extension_name, l0_ref, version, utc_now_iso())
        if self._in_tx:
            self._conn.execute(sql, params)
        else:
            with self._conn:
                self._conn.execute(sql, params)

    # --- View directories & binary cache ---

    def view_dir(self, view_name: str, *, reset: bool = False) -> Path:
        if not SOURCE_RE.match(view_name):
            raise ValidationError(f"Invalid view name: {view_name!r}")
        target = self.views_root / view_name
        if self.read_only:
            return target
        if reset and target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def cache_blob(
        self,
        data: bytes,
        *,
        mime_type: str | None = None,
        hint_name: str | None = None,
    ) -> Path:
        digest = hashlib.sha256(data).hexdigest()[:24]
        ext = ""
        if hint_name:
            ext = Path(hint_name).suffix
        if not ext and mime_type:
            ext = mimetypes.guess_extension(mime_type) or ""
        out = self.cache_blobs_dir / f"{digest}{ext}"
        if not out.exists():
            out.write_bytes(data)
        return out

    # --- Extension runs & Source state persistence ---

    def get_extension_version(self, extension_name: str) -> str | None:
        row = self._conn.execute(
            "SELECT version FROM extension_runs WHERE extension_name = ?",
            (extension_name,),
        ).fetchone()
        return str(row["version"]) if row else None

    def record_extension_run(self, extension_name: str, version: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO extension_runs (extension_name, version, last_run_at)
                VALUES (?, ?, ?)
                ON CONFLICT(extension_name) DO UPDATE SET
                    version = excluded.version,
                    last_run_at = excluded.last_run_at
                """,
                (extension_name, version, utc_now_iso()),
            )

    def get_source_state(self, source: str) -> SourceStateRow | None:
        row = self._conn.execute(
            "SELECT * FROM source_states WHERE source = ?",
            (source,),
        ).fetchone()
        if row is None:
            return None
        return SourceStateRow(
            source=row["source"],
            extension_name=row["extension_name"],
            extension_version=row["extension_version"],
            state=row["state"],
            category=row["category"],
            data=json.loads(row["data_json"]),
            failed_from_state=row["failed_from_state"],
            error_stage=row["error_stage"],
            error_version=row["error_version"],
            error_reason=row["error_reason"],
            error_sample=json.loads(row["error_sample_json"]) if row["error_sample_json"] else None,
            updated_at=row["updated_at"],
        )

    def save_source_state(self, row: SourceStateRow) -> None:
        row.updated_at = utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO source_states (
                    source, extension_name, extension_version, state, category, data_json,
                    failed_from_state, error_stage, error_version, error_reason,
                    error_sample_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source) DO UPDATE SET
                    extension_name = excluded.extension_name,
                    extension_version = excluded.extension_version,
                    state = excluded.state,
                    category = excluded.category,
                    data_json = excluded.data_json,
                    failed_from_state = excluded.failed_from_state,
                    error_stage = excluded.error_stage,
                    error_version = excluded.error_version,
                    error_reason = excluded.error_reason,
                    error_sample_json = excluded.error_sample_json,
                    updated_at = excluded.updated_at
                """,
                (
                    row.source,
                    row.extension_name,
                    row.extension_version,
                    row.state,
                    row.category,
                    json.dumps(row.data, ensure_ascii=False),
                    row.failed_from_state,
                    row.error_stage,
                    row.error_version,
                    row.error_reason,
                    json.dumps(row.error_sample, ensure_ascii=False) if row.error_sample is not None else None,
                    row.updated_at,
                ),
            )

    # --- Independent Ingestion Pipelines (1 source : N runs) ---

    def _row_to_pipeline(self, row: sqlite3.Row) -> PipelineRow:
        return PipelineRow(
            pipeline_id=row["pipeline_id"],
            source=row["source"],
            title=row["title"],
            extension_name=row["extension_name"],
            extension_version=row["extension_version"],
            state=row["state"],
            category=row["category"],
            data=json.loads(row["data_json"]),
            l0_refs=list(json.loads(row["l0_refs_json"])),
            failed_from_state=row["failed_from_state"],
            error_stage=row["error_stage"],
            error_version=row["error_version"],
            error_reason=row["error_reason"],
            error_sample=json.loads(row["error_sample_json"]) if row["error_sample_json"] else None,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def next_pipeline_id(self, source: str) -> str:
        rows = self._conn.execute(
            "SELECT pipeline_id FROM ingestion_pipelines WHERE source = ?",
            (source,),
        ).fetchall()
        max_n = 0
        prefix = f"{source}-"
        for r in rows:
            pid = str(r["pipeline_id"])
            if pid.startswith(prefix) and pid[len(prefix) :].isdigit():
                max_n = max(max_n, int(pid[len(prefix) :]))
        return f"{source}-{max_n + 1}"

    def get_pipeline(self, pipeline_id: str) -> PipelineRow | None:
        row = self._conn.execute(
            "SELECT * FROM ingestion_pipelines WHERE pipeline_id = ?",
            (pipeline_id,),
        ).fetchone()
        return self._row_to_pipeline(row) if row else None

    def list_pipelines(self, source: str | None = None) -> list[PipelineRow]:
        if source is not None:
            rows = self._conn.execute(
                "SELECT * FROM ingestion_pipelines WHERE source = ? ORDER BY seq DESC",
                (source,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM ingestion_pipelines ORDER BY seq DESC"
            ).fetchall()
        return [self._row_to_pipeline(r) for r in rows]

    def count_pipelines(self, source: str | None = None) -> int:
        if source is not None:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM ingestion_pipelines WHERE source = ?",
                (source,),
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) FROM ingestion_pipelines").fetchone()
        return int(row[0])

    def save_pipeline(self, row: PipelineRow) -> None:
        now = utc_now_iso()
        if not row.created_at:
            row.created_at = now
        row.updated_at = now
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO ingestion_pipelines (
                    pipeline_id, source, title, extension_name, extension_version,
                    state, category, data_json, l0_refs_json,
                    failed_from_state, error_stage, error_version, error_reason,
                    error_sample_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(pipeline_id) DO UPDATE SET
                    title = excluded.title,
                    extension_name = excluded.extension_name,
                    extension_version = excluded.extension_version,
                    state = excluded.state,
                    category = excluded.category,
                    data_json = excluded.data_json,
                    l0_refs_json = excluded.l0_refs_json,
                    failed_from_state = excluded.failed_from_state,
                    error_stage = excluded.error_stage,
                    error_version = excluded.error_version,
                    error_reason = excluded.error_reason,
                    error_sample_json = excluded.error_sample_json,
                    updated_at = excluded.updated_at
                """,
                (
                    row.pipeline_id,
                    row.source,
                    row.title,
                    row.extension_name,
                    row.extension_version,
                    row.state,
                    row.category,
                    json.dumps(row.data, ensure_ascii=False),
                    json.dumps(row.l0_refs, ensure_ascii=False),
                    row.failed_from_state,
                    row.error_stage,
                    row.error_version,
                    row.error_reason,
                    json.dumps(row.error_sample, ensure_ascii=False) if row.error_sample is not None else None,
                    row.created_at,
                    row.updated_at,
                ),
            )
