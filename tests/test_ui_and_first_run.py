"""End-to-end tests for first-run uninitialized state, beaverlife init, and minimal Web UI."""

from __future__ import annotations

from contextlib import redirect_stderr
from datetime import date
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from beaverlife.core.kernel import Kernel, init_home
from beaverlife.core.models import Document
from beaverlife.core.store import Store
from beaverlife.extensions import register_builtin_extensions
from beaverlife.ui import create_ui_server


class UiAndFirstRunTest(unittest.TestCase):
    def test_source_counts_cache_tracks_wal_and_slow_logs_redact_request_targets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "data"
            init_home(home, config_path=Path(tmp) / "config.json")
            writer = Store(home)
            server = create_ui_server(port=0, home=home)
            base = f"http://127.0.0.1:{server.server_port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def sources():
                with urlopen(f"{base}/api/sources?secret=private-value") as response:
                    return json.load(response)

            logs = io.StringIO()
            with redirect_stderr(logs), patch("beaverlife.ui._SLOW_REQUEST_SECONDS", 0), patch.object(
                Store, "count_l1_by_source", autospec=True, side_effect=Store.count_l1_by_source
            ) as scan:
                try:
                    raw, _ = writer.put_l0_bytes("rss", b"fixture")
                    self.assertEqual(sources()["totals"]["l1_records"], 0)
                    self.assertEqual(sources()["totals"]["l1_by_type"], {})
                    self.assertEqual(scan.call_count, 1)
                    writer.put_l1(Document("rss:1", "rss", "2026-01-01", "Private", provenance_refs=[raw.ref]),
                                  extension_name="rss", extension_version="1")
                    updated = sources()
                    self.assertEqual(updated["totals"]["l1_records"], 1)
                    rss = next(s for s in updated["sources"] if s["source"] == "rss")
                    self.assertEqual(rss["l1_by_type"], {"Document": 1})
                    self.assertEqual(rss["l1_count"], 1)
                    self.assertEqual(scan.call_count, 2)
                    with self.assertRaises(HTTPError) as error:
                        urlopen(f"{base}/private-path")
                    error.exception.close()
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join()
                    writer.close()
            self.assertIn("slow_request GET /api/sources status=200 elapsed_ms=", logs.getvalue())
            self.assertIn("slow_request GET other status=404", logs.getvalue())
            self.assertNotIn("private", logs.getvalue().lower())
            self.assertNotIn("127.0.0.1", logs.getvalue())

    def test_first_run_does_not_pollute_disk_and_transitions_on_init(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "fake_user_home"
            fake_home.mkdir()
            cfg_path = root / "config" / "config.json"
            ssd_data = root / "external_ssd" / "beaverlife-data"

            env = {
                k: v
                for k, v in os.environ.items()
                if k not in ("BEAVERLIFE_HOME", "BEAVERLIFE_CONFIG", "XDG_CONFIG_HOME")
            }
            env["HOME"] = str(fake_home)
            env["BEAVERLIFE_CONFIG"] = str(cfg_path)

            # 1. First-run CLI welcome must report initialized=False and NOT create ~/.beaverlife
            proc = subprocess.run(
                [sys.executable, "-m", "beaverlife", "welcome", "--json"],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            welcome = json.loads(proc.stdout)
            self.assertFalse(welcome["initialized"])
            self.assertEqual(welcome["origin"], "uninitialized")
            self.assertFalse((fake_home / ".beaverlife").exists())
            sources = {s["source"]: s for s in welcome["sources"]}
            self.assertEqual(set(sources), {"wechat", "imessage", "apple-mail", "rss", "immich", "web", "pi"})
            self.assertEqual(sources["wechat"]["title"], "WeChat")
            self.assertEqual(welcome["pipelines"], [])
            self.assertEqual(len(sources["wechat"]["steps"]), 5)

            # 2. Start minimal Web UI against uninitialized config
            old_home = os.environ.get("HOME")
            old_bh = os.environ.pop("BEAVERLIFE_HOME", None)
            os.environ["HOME"] = str(fake_home)
            server = create_ui_server("127.0.0.1", 0, config_path=cfg_path, cli_cmd="beaverlife")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                base = f"http://127.0.0.1:{port}"

                with urlopen(f"{base}/") as resp:
                    html = resp.read().decode("utf-8")
                self.assertIn("<title>Life Tracker</title>", html)
                self.assertIn("Life Tracker", html)
                self.assertNotIn('data-tab="pipelines"', html)
                self.assertIn('id="connected-sources"', html)
                self.assertIn("New connection", html)
                self.assertIn("Connections", html)
                self.assertIn('data-tab="flow"', html)
                self.assertIn('id="tab-flow"', html)
                self.assertNotIn("WeChat", html)
                self.assertIn('type="module" src="/static/app.js"', html)
                self.assertIn('data-tab="statistics"', html)
                self.assertIn('id="stats-date"', html)
                self.assertIn('id="calendar"', html)
                self.assertIn('id="day-summary"', html)
                self.assertNotIn('id="stats-period"', html)
                for asset in ("app.js", "format.js", "heatmap.js", "samples.js", "flow.js", "style.css"):
                    with urlopen(f"{base}/static/{asset}") as resp:
                        self.assertTrue(resp.read())
                        self.assertEqual(resp.headers.get_content_type(),
                                         "text/css" if asset.endswith(".css") else "text/javascript")
                with urlopen(f"{base}/api/activity") as resp:
                    self.assertEqual(json.load(resp), {})
                with urlopen(f"{base}/api/statistics") as resp:
                    self.assertEqual(json.load(resp), {"today": date.today().isoformat(), "daily": {}, "totals": {}})
                    self.assertEqual(resp.headers["Cache-Control"], "no-store")
                with urlopen(f"{base}/api/samples?type=Entity") as resp:
                    self.assertEqual(json.load(resp), [])
                    self.assertEqual(resp.headers["Cache-Control"], "no-store")

                with urlopen(f"{base}/api/sources") as resp:
                    api_first = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(api_first["initialized"])
                self.assertEqual(api_first["app_name"], "Life Tracker")
                self.assertIn("github.com/daya0576/beaverlife", api_first["repo_url"])
                self.assertEqual(api_first["totals"]["l0_bytes"], 0)
                self.assertEqual({s["group"] for s in api_first["sources"]}, {"Message", "Document", "Media"})
                self.assertEqual(api_first["pipelines"], [])
                previews = next(s["previews"] for s in api_first["sources"] if s["source"] == "wechat")
                paths = {p["platform"]: [s["label"] for s in p["steps"]] for p in previews}
                self.assertEqual(paths["iOS"][0], "iPhone backup")
                self.assertEqual(paths["iOS"][-1], "Import chats (L1)")
                self.assertEqual(paths["macOS"][0], "Desktop sign-in")
                self.assertEqual(paths["macOS"][-1], "Merge messages (L1)")
                self.assertTrue(all(not s["archives"] for s in api_first["sources"]))
                self.assertFalse((fake_home / ".beaverlife").exists())

                with urlopen(f"{base}/welcome/wechat.md") as resp:
                    md_first = resp.read().decode("utf-8")
                self.assertIn("First run — storage directory has NOT been initialized yet.", md_first)
                self.assertIn('beaverlife init "<data_dir>"', md_first)
                self.assertIn("beaverlife start wechat", md_first)
                self.assertIn("State machine:", md_first)

                with self.assertRaises(HTTPError) as ctx:
                    urlopen(f"{base}/welcome/nonexistent.md")
                try:
                    self.assertEqual(ctx.exception.code, 404)
                finally:
                    ctx.exception.close()

                # 3. Initialize storage on external SSD path and verify live Web UI transition
                res = init_home(ssd_data, config_path=cfg_path)
                self.assertTrue(res.initialized)
                self.assertTrue((ssd_data / "core.db").is_file())
                self.assertEqual(cfg_path.stat().st_mode & 0o777, 0o600)

                kernel = Kernel(ssd_data)
                try:
                    register_builtin_extensions(kernel)
                    p1 = kernel.start_pipeline("wechat")
                    self.assertEqual(p1["pipeline_id"], "wechat-1")
                    self.assertEqual(p1["title"], "WeChat")
                    self.assertEqual(len(p1["steps"]), 5)
                    for i, kind in enumerate(("ios_backup", "json_sync", "json_sync")):
                        archive, _ = kernel.store.put_l0_bytes(
                            "wechat", bytes([i]), filename=f"archive-{i}",
                            metadata={"archive_kind": kind, "private_note": "not for the UI"},
                        )
                        if i == 0:
                            kernel.store.mark_l0_processed("wechat", archive.ref, "1")
                finally:
                    kernel.close()

                with urlopen(f"{base}/api/sources") as resp:
                    api_ready = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(api_ready["initialized"])
                self.assertEqual(next(s["previews"] for s in api_ready["sources"] if s["source"] == "wechat"), previews)
                self.assertEqual(Path(api_ready["home"]), ssd_data.resolve())
                self.assertEqual([p["pipeline_id"] for p in api_ready["pipelines"]], ["wechat-1"])

                with urlopen(f"{base}/") as resp:
                    html_ready = resp.read().decode("utf-8")
                self.assertEqual(html, html_ready)
                archives = next(s["archives"] for s in api_ready["sources"] if s["source"] == "wechat")
                self.assertEqual([(a["kind"], a["count"], a["bytes"]) for a in archives],
                                 [("ios_backup", 1, 1)])
                self.assertEqual(set(archives[0]), {"kind", "count", "bytes", "latest"})
                self.assertNotIn("data", api_ready["pipelines"][0])
                self.assertIn("Live sync", [step["label"] for step in api_ready["pipelines"][0]["steps"]])
                for route in ("api/samples", "api/samples?type=Invalid", "api/samples?day=2025-02-29",
                              "api/samples?type=Message&limit=100", "static/../ui.py"):
                    with self.assertRaises(HTTPError) as err:
                        urlopen(f"{base}/{route}")
                    self.assertEqual(err.exception.code, 404 if route.startswith("static") else 400)
                    err.exception.close()

                with urlopen(f"{base}/welcome/wechat.md") as resp:
                    md_ready = resp.read().decode("utf-8")
                self.assertIn("Storage is initialized at", md_ready)
                self.assertIn(str(ssd_data.resolve()), md_ready)
            finally:
                server.shutdown()
                server.server_close()
                if old_home is not None:
                    os.environ["HOME"] = old_home
                if old_bh is not None:
                    os.environ["BEAVERLIFE_HOME"] = old_bh


if __name__ == "__main__":
    unittest.main()
