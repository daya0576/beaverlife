"""Read-only L1 inspection: calendar counts and bounded random samples."""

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
_HAS_OFFSET = "time GLOB '*[Zz]' OR time GLOB '*[+-]??:??'"
_LOCAL_DAY = f"CASE WHEN {_HAS_OFFSET} THEN date(time, 'localtime') ELSE date(time) END"
_LOCAL_TIME = f"""CASE WHEN {_HAS_OFFSET} THEN strftime('%H:%M:%f', time, 'localtime')
                  ELSE strftime('%H:%M:%f', time) END"""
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


@dataclass
class Statistics:
    totals: dict[str, dict[str, int]] = field(default_factory=dict)
    daily: DailyCounts = field(default_factory=dict)
    calendar: DailyCounts = field(default_factory=dict)


class ActivityCache:
    """Share one aggregate across requests; invalidate on DB or WAL writes."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._key = None
        self._stats = Statistics()

    def get(self, home: Path) -> DailyCounts:
        return self.statistics(home).calendar

    def statistics(self, home: Path) -> Statistics:
        db = home / "core.db"
        with self._lock:
            key = (db, _revision(db), _revision(home / "core.db-wal"))
            if key[1] is None:
                return Statistics()
            if key == self._key:
                return self._stats

            stats = Statistics()
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                conn.execute("PRAGMA temp_store=MEMORY")
                for source, kind, day, count in conn.execute(
                    f"SELECT source, type, {_LOCAL_DAY} AS day, count(*) "
                    "FROM l1_primitives GROUP BY source, type, day"
                ):
                    totals = stats.totals.setdefault(source, {})
                    totals[kind] = totals.get(kind, 0) + count
                    if day and "0001-01-01" <= day <= "9999-12-31":
                        series = stats.daily.setdefault(source, {}).setdefault(kind, {})
                        series[day] = count
                        # Dated entities contribute to the cards, not the activity calendar.
                        if kind != "Entity":
                            stats.calendar.setdefault(source, {})[kind] = series
            self._key = key
            self._stats = stats
            return stats


def timeline_l1(home: Path | None, *, day: str, kind: str = "", source: str = "", offset: int = 0):
    """A stable page of one local day's records, with no raw archives or full bodies."""
    if not day or kind not in ("", "Message", "Document", "Media") or not 0 <= offset <= 2**63 - 1:
        raise ValidationError("Invalid timeline filters")
    return _select_l1(home, day, kind, source, offset)


def sample_l1(
    home: Path | None, *, day: str = "", kind: str = "", source: str = ""
) -> list[dict[str, Any]]:
    """Select at most ten rows total. No joins to current identities or L0 reads."""
    return _select_l1(home, day, kind, source, None)


def _select_l1(home, day, kind, source, offset):
    if not day and not kind:
        raise ValidationError("Select a date or primitive type")
    if kind and kind not in VALID_PRIMITIVE_TYPES:
        raise ValidationError("Unknown primitive type")
    clauses: list[str] = []
    args: list[str | int] = []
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
    # Sort IDs only, not potentially large documents or messages.
    table = "l1_primitives INDEXED BY idx_l1_time" if day else "l1_primitives"
    if offset is None:
        order = "random() LIMIT 10"
        sort = "type, time, id"
    else:
        sort = f"{_LOCAL_TIME}, id"
        order = f"{sort} LIMIT 10 OFFSET ?"
        args.append(offset)
    sql = f"""SELECT *, {_LOCAL_TIME} AS local_time FROM l1_primitives WHERE rowid IN (
        SELECT rowid FROM {table} WHERE {' AND '.join(clauses)} ORDER BY {order}
    ) ORDER BY {sort}"""
    with closing(sqlite3.connect((home / "core.db").as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if offset is not None:
            return [_preview(row) for row in conn.execute(sql, args)]
        return [
            {
                **json.loads(row["payload_json"]),
                "id": row["id"], "source": row["source"], "time": row["time"], "type": row["type"],
                "metadata": json.loads(row["metadata_json"]),
                "provenance_refs": json.loads(row["provenance_json"]),
            }
            for row in conn.execute(sql, args)
        ]


def _preview(row):
    payload = json.loads(row["payload_json"])
    kind = row["type"]
    if kind == "Message":
        title, text = payload["sender"], payload["body"]
    elif kind == "Media":
        title, text = payload["caption"], payload["place"] or ""
    else:
        title, text = payload["title"], payload["text"]
    return {
        "id": row["id"], "source": row["source"], "type": kind,
        "time": row["local_time"][:5] if len(row["time"]) > 10 else "",
        "title": title[:160], "text": text[:500],
    }
