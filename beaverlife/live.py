"""Local status shared by the sync scheduler and the read-only connections UI."""

from datetime import date, datetime, timedelta
import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile


_STATUSES = ("running", "success", "failed")


def _days(today: date) -> list[str]:
    return [(today - timedelta(days=n)).isoformat() for n in (2, 1, 0)]


def _read(home: Path) -> dict:
    try:
        data = json.loads((home / "live.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


class LiveRuns:
    """Single scheduler writer. Membership, not import success, indicates live sync."""

    def __init__(self, home: Path, targets: list[str]):
        self.home = home
        previous = _read(home)
        self.runs = {target: previous.get(target, {}) for target in targets}
        self.publish()

    def record(self, target: str, status: str, *, at: datetime | None = None, delta: int | None = None):
        if status not in _STATUSES:
            raise ValueError("Unknown sync status")
        when = (at or datetime.now()).astimezone()
        day = when.date().isoformat()
        self.runs[target][day] = {"status": status, "time": when.strftime("%H:%M"), "delta": delta}
        self.publish()

    def publish(self):
        days = _days(date.today())
        for key, runs in self.runs.items():
            self.runs[key] = {d: runs[d] for d in days if isinstance(runs, dict) and d in runs}
        with NamedTemporaryFile(mode="w", dir=self.home, delete=False) as out:
            json.dump(self.runs, out)
        Path(out.name).replace(self.home / "live.json")


def attach_live_days(home: Path, pipelines: list[dict], today: date) -> None:
    """Project only the last outcome per server-local day, never raw scheduler output."""
    runs = _read(home)
    days = _days(today)
    for pipe in pipelines:
        pipe.pop("live_days", None)
        history = runs.get(pipe["pipeline_id"])
        if not isinstance(history, dict):
            continue
        entries = []
        for day in days:
            saved = history.get(day)
            entry = {"date": day, "status": "none"}
            if isinstance(saved, dict) and saved.get("status") in _STATUSES:
                status = saved["status"]
                entry["status"] = "unfinished" if status == "running" and day != days[-1] else status
                if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(saved.get("time"))):
                    entry["time"] = saved["time"]
                if type(saved.get("delta")) is int:
                    entry["delta"] = saved["delta"]
            entries.append(entry)
        pipe["live_days"] = entries
