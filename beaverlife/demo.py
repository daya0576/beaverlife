"""Build the read-only demo without opening a Beaverlife home.

Export for a static web host: uv run python -m beaverlife.demo dist/demo
Serve only the exported directory, never the personal API.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import json
from pathlib import Path
import re
import shutil

_STATIC = Path(__file__).with_name("static")
_TITLES = {"immich": "Immich", "apple-mail": "Apple Mail", "imessage": "iMessage", "rss": "RSS", "wechat": "WeChat"}


def _catalog(snapshot: dict, previews: dict) -> dict:
    sources = []
    pipelines = []
    totals = Counter()
    for name, title in _TITLES.items():
        item = snapshot["sources"][name]
        counts = item["counts"]
        totals.update(counts)
        source = {
            "source": name, "title": title, "icon": "photo" if name == "immich" else name,
            "l0_count": item["archives"], "l0_bytes": item["bytes"],
            "l1_by_type": counts, "l1_count": sum(counts.values()), "previews": previews[name],
            "pipeline": [{"input": "L1", "output": "View:search", "version": "0.1.0"}],
        }
        sources.append(source)
        for path in previews[name]:
            platform = path["platform"]
            # This snapshot has one imported connection per source and a pending desktop import.
            pending = name == "wechat" and platform == "macOS"
            steps = path["steps"][-2:] if name == "wechat" and not pending else path["steps"]
            statuses = ["done"] * len(steps)
            if pending:
                statuses[1:] = ["waiting"] + ["pending"] * (len(steps) - 2)
            pipelines.append({
                "source": name, "title": "Field Notes" if name == "rss" else title, "icon": source["icon"],
                "pipeline_id": f"demo-{name}", "platform": platform, "category": "waiting" if pending else "idle",
                "steps": [dict(step, status=status) for step, status in zip(steps, statuses)],
                "past": name == "wechat" and not pending,
                "l0_count": 0 if pending else item["archives"], "l0_bytes": 0 if pending else item["bytes"],
                "flow": None if pending else {"count": item["archives"], "bytes": item["bytes"]},
                "live_days": [{"date": day, "status": "none" if n is None else "success", "delta": n}
                              for day, n in item["sync"].items()],
            })
    return {
        "initialized": True, "home": "~/Beaverlife/Demo", "sources": sources, "pipelines": pipelines,
        "totals": {"l0_archives": sum(s["l0_count"] for s in sources), "l0_bytes": sum(s["l0_bytes"] for s in sources),
                   "l1_by_type": dict(totals), "l1_records": sum(totals.values())},
    }


def demo_page(previews: dict, *, assets: str = "/static/") -> bytes:
    snapshot = json.loads((_STATIC / "demo-counts.json").read_text("utf-8"))
    day = date.fromisoformat(snapshot["today"])
    data = {
        "today": day.isoformat(), "catalog": _catalog(snapshot, previews),
        "months": {name: row["daily"] for name, row in snapshot["sources"].items()},
    }
    payload = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    page = (_STATIC / "index.html").read_text("utf-8")
    page = page.replace('<link rel="preload" as="fetch" href="/api/sources" crossorigin>',
                        '<meta http-equiv="Content-Security-Policy" content="connect-src \'none\'; base-uri \'none\'">')
    page = page.replace("Life Tracker", "Beaverlife").replace("/static/", assets)
    page = page.replace("<title>Beaverlife</title>", "<title>Beaverlife Demo</title>")
    page = re.sub(r'href="[^"]+" data-tab="(\w+)"', r'href="#\1" data-tab="\1"', page)
    page = page.replace('<section id="tab-home">',
                        f'<p class="demo-note">Snapshot · {day:%b %d, %Y} · Real counts, fictional details</p>\n'
                        '    <section id="tab-home">')
    page = page.replace("</body>", f'<script type="application/json" id="demo-data">{payload}</script>\n</body>')
    return page.encode()


if __name__ == "__main__":
    from beaverlife.ui import _ASSETS, _connection_previews

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New directory to publish on a static host")
    output = parser.parse_args().output
    output.mkdir(parents=True, exist_ok=False)
    for route, (name, _) in _ASSETS.items():
        if route.startswith("/static/"):
            shutil.copyfile(_STATIC / name, output / name)
    (output / "index.html").write_bytes(demo_page(_connection_previews(), assets="./"))
