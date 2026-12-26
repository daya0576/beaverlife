"""Read-only L1 inspection: calendar counts, random samples and recent records."""

from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, timedelta
import json
from pathlib import Path
import sqlite3
from threading import Lock
from typing import Any

from beaverlife.core.models import VALID_PRIMITIVE_TYPES, ValidationError

# Interpret timestamps with an offset as instants. A date or naive local time
# already refers to the server's wall clock. Both queries must agree on the day.
_LOCAL_DAY = """CASE WHEN time GLOB '*[Zz]' OR time GLOB '*[+-]??:??'
                     THEN date(time, 'localtime') ELSE date(time) END"""
_DATED = "type IN ('Message', 'Document', 'Media') AND time IS NOT NULL"
_INSTANT = """CASE WHEN time GLOB '*[Zz]' OR time GLOB '*[+-]??:??'
                   THEN julianday(time) ELSE julianday(time, 'utc') END"""
DailyCounts = dict[str, dict[str, dict[str, int]]]
_ArchiveGroups = dict[str, dict[str, list[tuple[str, str | None, int]]]]


def _revision(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    if not stat.st_size:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def database_revision(db: Path):
    """Include pending WAL changes as well as replacements and checkpoints."""
    return db, _revision(db), _revision(db.with_name(db.name + "-wal"))


@dataclass
class Statistics:
    totals: dict[str, dict[str, int]] = field(default_factory=dict)
    daily: DailyCounts = field(default_factory=dict)
    calendar: DailyCounts = field(default_factory=dict)

    def add(self, source: str, kind: str, day: str | None, count: int) -> None:
        totals = self.totals.setdefault(source, {})
        totals[kind] = totals.get(kind, 0) + count
        if day and "0001-01-01" <= day <= "9999-12-31":
            series = self.daily.setdefault(source, {}).setdefault(kind, {})
            series[day] = series.get(day, 0) + count
            if kind != "Entity":
                self.calendar.setdefault(source, {})[kind] = series


class ActivityCache:
    """Share one aggregate across requests; invalidate on DB or WAL writes."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._key = None
        self._stats = Statistics()
        self._groups: _ArchiveGroups = {}

    def get(self, home: Path) -> DailyCounts:
        return self.statistics(home).calendar

    def statistics(self, home: Path, *, scope: tuple[str, frozenset[str]] | None = None) -> Statistics:
        db = home / "core.db"
        with self._lock:
            key = database_revision(db)
            if key[1] is None:
                return Statistics()
            if key != self._key:
                self._load(db)
                self._key = key
            if scope is None:
                return self._stats

            source, refs = scope
            stats = Statistics()
            for provenance, rows in self._groups.get(source, {}).items():
                # Match a group once, even if several of its archives belong to this connection.
                if not refs.isdisjoint(json.loads(provenance)):
                    for kind, day, count in rows:
                        stats.add(source, kind, day, count)
            return stats

    def _load(self, db: Path) -> None:
        # Keep counts per distinct archive set, never individual records or payloads.
        groups: _ArchiveGroups = {}
        stats = Statistics()
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA temp_store=MEMORY")
            for source, kind, day, provenance, count in conn.execute(
                f"SELECT source, type, {_LOCAL_DAY} AS day, provenance_json, count(*) "
                "FROM l1_primitives GROUP BY source, type, day, provenance_json"
            ):
                stats.add(source, kind, day, count)
                groups.setdefault(source, {}).setdefault(provenance, []).append((kind, day, count))
        self._stats = stats
        self._groups = groups


def day_filter(day: str) -> tuple[list[str], list[str]]:
    """Match the same server-local day in indexed sample and connection queries."""
    clauses: list[str] = []
    args: list[str] = []
    try:
        selected = date.fromisoformat(day)
        if selected.isoformat() != day:
            raise ValueError
    except ValueError as exc:
        raise ValidationError("Expected a calendar date (YYYY-MM-DD)") from exc
    # Bound the indexed scan before applying the exact local-day expression.
    # Allow for both the original offset and the server's offset.
    if date.min.year < selected.year < date.max.year:
        clauses.append("time >= ? AND time < ?")
        args.extend([(selected - timedelta(days=2)).isoformat(), (selected + timedelta(days=3)).isoformat()])
    clauses.extend([_DATED, f"{_LOCAL_DAY} = ?"])
    args.append(day)
    return clauses, args


def sample_l1(
    home: Path | None, *, day: str = "", kind: str = "", source: str = ""
) -> list[dict[str, Any]]:
    """Select at most ten rows total. No joins to current identities or L0 reads."""
    if not day and not kind:
        raise ValidationError("Select a date or primitive type")
    if kind and kind not in VALID_PRIMITIVE_TYPES:
        raise ValidationError("Unknown primitive type")
    clauses, args = day_filter(day) if day else ([], [])
    if kind:
        clauses.append("type = ?")
        args.append(kind)
    if source:
        clauses.append("source = ?")
        args.append(source)
    if home is None or not (home / "core.db").is_file():
        return []
    # Randomize row IDs only, not potentially large documents or messages.
    table = "l1_primitives INDEXED BY idx_l1_time" if day else "l1_primitives"
    sql = f"""SELECT * FROM l1_primitives WHERE rowid IN (
        SELECT rowid FROM {table} WHERE {' AND '.join(clauses)} ORDER BY random() LIMIT 10
    ) ORDER BY type, time, id"""
    with closing(sqlite3.connect((home / "core.db").as_uri() + "?mode=ro", uri=True)) as conn:
        return _records(conn, sql, args)


def latest_l1(
    home: Path, kind: str, *, source: str = "", refs: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Return the latest ten events, with undated records last in update order."""
    if kind not in VALID_PRIMITIVE_TYPES:
        raise ValidationError("Unknown primitive type")
    if refs is not None and not refs:
        return []
    where, args = "type = ?", [kind]
    if source:
        where += " AND source = ?"
        args.append(source)
    if refs is not None:
        where += """ AND EXISTS (
            SELECT 1 FROM json_each(provenance_json)
            WHERE value IN (SELECT value FROM json_each(?))
        )"""
        args.append(json.dumps(list(refs)))

    with closing(sqlite3.connect((home / "core.db").as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("BEGIN")  # Keep the cutoff and the page on the same snapshot.
        # Seek backwards on the time index for high-volume streams. Offsets can
        # reorder nearby dates, so include two extra days before ranking instants.
        table = "l1_primitives"
        if kind in ("Message", "Media"):
            cutoff = conn.execute(f"""
                SELECT date(time, '-2 days') FROM l1_primitives INDEXED BY idx_l1_time
                WHERE {where} AND julianday(time) IS NOT NULL
                ORDER BY time DESC LIMIT 1 OFFSET 9
            """, args).fetchone()
            if cutoff and cutoff[0]:
                table += " INDEXED BY idx_l1_time"
                where += " AND time >= ?"
                args.append(cutoff[0])
        sql = f"""SELECT * FROM {table} WHERE {where}
                  ORDER BY {_INSTANT} DESC, updated_at DESC, rowid DESC LIMIT 10"""
        return _records(conn, sql, args)


def _records(conn: sqlite3.Connection, sql: str, args: list[str]) -> list[dict[str, Any]]:
    conn.row_factory = sqlite3.Row
    return [
        {
            **json.loads(row["payload_json"]),
            "id": row["id"], "source": row["source"], "time": row["time"], "type": row["type"],
            "metadata": json.loads(row["metadata_json"]),
            "provenance_refs": json.loads(row["provenance_json"]),
        }
        for row in conn.execute(sql, args)
    ]
