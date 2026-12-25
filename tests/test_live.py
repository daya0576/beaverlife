from datetime import datetime, timedelta
import json

from beaverlife.live import LiveRuns, attach_live_days


def test_live_days_follow_scheduler_membership_and_last_result(tmp_path):
    today = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
    yesterday = today - timedelta(days=1)
    active = {"pipeline_id": "rss-1"}
    inactive = {"pipeline_id": "rss-2"}
    runs = LiveRuns(tmp_path, ["rss-1", "rss-2"])
    runs.record("rss-1", "success", at=today - timedelta(days=3))
    runs.record("rss-1", "failed", at=yesterday)
    runs.record("rss-1", "running", at=today)
    runs.record("rss-2", "success", at=today)
    attach_live_days(tmp_path, [active], today.date())
    assert [day["status"] for day in active["live_days"]] == ["none", "failed", "running"]

    runs = LiveRuns(tmp_path, ["rss-1"])
    runs.record("rss-1", "success", at=today + timedelta(minutes=1), delta=0)
    attach_live_days(tmp_path, [active, inactive], today.date())
    assert active["live_days"] == [
        {"date": (today - timedelta(days=2)).date().isoformat(), "status": "none"},
        {"date": yesterday.date().isoformat(), "status": "failed", "time": "12:00"},
        {"date": today.date().isoformat(), "status": "success", "time": "12:01", "delta": 0},
    ]
    assert "live_days" not in inactive
    attach_live_days(tmp_path, [active], (today + timedelta(days=1)).date())
    assert [d["status"] for d in active["live_days"]] == ["failed", "success", "none"]


def test_no_implicit_live_status_or_raw_log_fields(tmp_path):
    today = datetime.now().date()
    pipe = {"pipeline_id": "feed-1", "category": "idle", "state": "done"}
    file = tmp_path / "live.json"
    for data in ("", "not json", "[]", '{"feed-1":null}'):
        file.write_text(data)
        attach_live_days(tmp_path, [pipe], today)
        assert "live_days" not in pipe
    file.write_text(json.dumps({"feed-1": {
        (today - timedelta(days=1)).isoformat(): {"status": "running"},
        today.isoformat(): {"status": "failed", "message": "private detail"},
    }}))
    attach_live_days(tmp_path, [pipe], today)
    assert [d["status"] for d in pipe["live_days"]] == ["none", "unfinished", "failed"]
    assert "private" not in json.dumps(pipe)
