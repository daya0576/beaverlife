"""Guard the boundary between the static demo and the personal service."""

from datetime import date
import json
from pathlib import Path
import threading
from unittest.mock import patch
from urllib.request import urlopen

from beaverlife import demo, ui


def test_demo_fixture_contains_only_aggregate_counts():
    snapshot = json.loads((Path(demo.__file__).parent / "static/demo-counts.json").read_text())
    assert set(snapshot) == {"today", "sources"}
    today = date.fromisoformat(snapshot["today"])
    assert set(snapshot["sources"]) == {"apple-mail", "imessage", "immich", "wechat", "rss"}
    for item in snapshot["sources"].values():
        assert set(item) == {"archives", "bytes", "counts", "daily", "sync"}
        assert set(item["counts"]) <= {"Message", "Media", "Document", "Entity"}
        assert set(item["daily"]) == set(item["counts"]) - {"Entity"}
        numbers = [item["archives"], item["bytes"], *item["counts"].values()]
        for day, delta in item["sync"].items():
            assert date.fromisoformat(day) <= today
            if delta is not None:
                numbers.append(delta)
        for kind, months in item["daily"].items():
            series = []
            for month, counts in months.items():
                assert date.fromisoformat(f"{month}-{len(counts):02}") <= today
                series.extend(counts)
            assert sum(series) == item["counts"][kind]
            numbers.extend(series)
        assert all(type(n) is int and n >= 0 for n in numbers)


def test_demo_never_resolves_live_storage_or_preloads_api():
    with ui.create_ui_server(port=0) as server, patch.object(ui, "resolve_home") as resolve:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path in ("/demo", "/demo/"):
                with urlopen(f"http://127.0.0.1:{server.server_port}{path}") as response:
                    page = response.read().decode()
                assert "connect-src 'none'" in page
                assert "/api/" not in page
                assert 'id="demo-data"' in page
                for tab in ("home", "statistics", "connections", "flow"):
                    assert f'href="#{tab}"' in page
            resolve.assert_not_called()
        finally:
            server.shutdown()
            thread.join()
