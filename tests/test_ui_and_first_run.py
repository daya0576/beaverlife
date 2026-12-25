"""End-to-end tests for first-run uninitialized state, beaverlife init, and minimal Web UI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from beaverlife.core.kernel import Kernel, init_home
from beaverlife.extensions import register_builtin_extensions
from beaverlife.ui import create_ui_server


class UiAndFirstRunTest(unittest.TestCase):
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
            self.assertEqual(len(welcome["sources"]), 1)
            self.assertEqual(welcome["sources"][0]["source"], "wechat")
            self.assertEqual(welcome["sources"][0]["title"], "WeChat")
            self.assertEqual(welcome["pipelines"], [])
            self.assertEqual(len(welcome["sources"][0]["steps"]), 4)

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
                self.assertIn("Pipelines", html)
                self.assertIn("Data Sources", html)
                self.assertIn("src-tile", html)
                self.assertIn("data-prompt=", html)
                self.assertIn("WeChat", html)
                self.assertIn("/welcome/", html)

                with urlopen(f"{base}/api/sources") as resp:
                    api_first = json.loads(resp.read().decode("utf-8"))
                self.assertFalse(api_first["initialized"])
                self.assertEqual(api_first["app_name"], "Life Tracker")
                self.assertIn("github.com/daya0576/beaverlife", api_first["repo_url"])
                self.assertEqual(api_first["totals"]["l0_bytes"], 0)
                self.assertEqual(api_first["sources"][0]["group"], "Message")
                self.assertEqual(api_first["pipelines"], [])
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
                    p1 = kernel.start_pipeline("wechat", {"mode": "history"})
                    p2 = kernel.start_pipeline("wechat", {"mode": "live"})
                    self.assertEqual(p1["pipeline_id"], "wechat-1")
                    self.assertEqual(p2["pipeline_id"], "wechat-2")
                finally:
                    kernel.close()

                with urlopen(f"{base}/api/sources") as resp:
                    api_ready = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(api_ready["initialized"])
                self.assertEqual(Path(api_ready["home"]), ssd_data.resolve())
                self.assertEqual([p["pipeline_id"] for p in api_ready["pipelines"]], ["wechat-2", "wechat-1"])

                with urlopen(f"{base}/") as resp:
                    html_ready = resp.read().decode("utf-8")
                self.assertIn("WeChat · History Archive", html_ready)
                self.assertIn("WeChat · Desktop Live", html_ready)
                self.assertIn("sm-box", html_ready)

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
