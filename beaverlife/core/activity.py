"""Read-only L1 inspection: calendar counts and bounded random samples."""

from contextlib import closing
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
DailyCounts = dict[str, dict[str, dict[str, int]]]


def _revision(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    if not stat.st_size:
        return None
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


class ActivityCache:
    """Share one aggregate across requests; invalidate on DB or WAL writes."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._key = None
        self._counts: DailyCounts = {}

    def get(self, home: Path) -> DailyCounts:
        db = home / "core.db"
        with self._lock:
            key = (db, _revision(db), _revision(home / "core.db-wal"))
            if key[1] is None:
                return {}
            if key == self._key:
                return self._counts

            counts: DailyCounts = {}
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                conn.execute("PRAGMA temp_store=MEMORY")
                for source, kind, day, count in conn.execute(
                    f"SELECT source, type, {_LOCAL_DAY} AS day, count(*) "
                    f"FROM l1_primitives WHERE {_DATED} GROUP BY source, type, day"
                ):
                    if day and "0001-01-01" <= day <= "9999-12-31":
                        counts.setdefault(source, {}).setdefault(kind, {})[day] = count
            self._key = key
            self._counts = counts
            return counts


def sample_l1(
    home: Path | None, *, day: str = "", kind: str = "", source: str = ""
) -> list[dict[str, Any]]:
    """Select at most ten rows total. No joins to current identities or L0 reads."""
    if not day and not kind:
        raise ValidationError("Select a date or primitive type")
    if kind and kind not in VALID_PRIMITIVE_TYPES:
        raise ValidationError("Unknown primitive type")
    clauses: list[str] = []
    args: list[str] = []
    if day:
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
