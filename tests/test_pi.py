import json
import socket
from threading import Thread
from urllib.request import urlopen

import pytest

from beaverlife.core.kernel import Kernel
from beaverlife.extensions import register_builtin_extensions
from beaverlife.pi_export import export
from beaverlife.ui import _flow_rows, create_ui_server


def turn(key, role, content, **extra):
    return json.dumps({
        "type": "message", "id": str(key), "timestamp": f"2025-01-01T12:00:0{key}Z",
        "message": {"role": role, "content": content, **extra},
    }) + "\n"


@pytest.fixture
def library(tmp_path):
    root = tmp_path / "sessions"
    project = root / "private-project"
    project.mkdir(parents=True)
    file = project / "session.jsonl"
    file.write_text(
        '{"type":"session","id":"s1","cwd":"private-path"}\n'
        + turn(1, "system", "private-system")
        + turn(2, "user", [{"type": "text", "text": "Question"}, {"type": "image", "data": "private-image"}])
        + turn(3, "assistant", "private-progress", stopReason="toolUse")
        + turn(4, "toolResult", "private-tool")
        + turn(5, "assistant", [{"type": "thinking", "thinking": "private-thinking"},
                               {"type": "text", "text": "Answer"}], stopReason="stop")
        + turn(6, "assistant", "private-abort", stopReason="aborted")
        + turn(7, "user", '<skill name="example" location="private-path">\nprivate-skill\n</skill>\n\nArgument')
    )
    (project / "link.jsonl").symlink_to(file)
    kernel = Kernel(tmp_path / "store")
    register_builtin_extensions(kernel)
    yield kernel, root, file
    kernel.close()


def test_pi_projection_references_and_identity(library, tmp_path, monkeypatch):
    kernel, root, file = library
    mirror = tmp_path / "mirror"
    assert export(root, mirror) == (1, 3)
    projection, = mirror.glob("portable/*.jsonl")
    assert "private" not in projection.read_text()
    for path in (root, mirror):
        target = kernel.start_pipeline("pi", {"path": str(path), "label": path.name})["pipeline_id"]
        result = kernel.act(target, "import")
        assert result["category"] == "idle" and result["l0_count"] == 1
        assert result["title"].endswith(path.name)
    assert all(r.external_uri and not r.blob_relpath for r in kernel.store.list_l0("pi"))
    monkeypatch.setenv("HOME", str(tmp_path.resolve()))
    rows = _flow_rows(kernel.home, {"type": ["Reference"], "source": ["pi"], "kind": ["reference"]})
    assert {(r["device"], r["host"], r["path"]) for r in rows} == {
        (p.name, socket.gethostname(), "~/" + p.name) for p in (root, mirror)
    }
    assert str(tmp_path) not in json.dumps(rows) and "private" not in json.dumps(rows)
    assert kernel.store.count_l1("pi") == 3
    assert not kernel.call_tool("search", source="pi", query="private")
    hit, = kernel.call_tool("search", source="pi", query="Answer")
    assert hit["snippet"] == "[assistant] Answer"
    record = kernel.call_tool("get", id=hit["id"])
    assert len(record["provenance_refs"]) == 2
    assert record["sender"] == "assistant"
    assert [m["body"] for m in record["thread_context"]] == ["Question", "Answer", "/skill:example Argument"]


def test_pi_delta_live_and_retry(library):
    kernel, root, file = library
    target = kernel.start_pipeline("pi", {"path": str(root)})["pipeline_id"]
    line = turn(8, "user", "Followup")
    with file.open("a") as out:
        out.write(line[:10])
    assert kernel.act(target, "import")["category"] == "idle"
    assert kernel.store.count_l1("pi") == 3
    with file.open("a") as out:
        out.write(line[10:])
    hit, = kernel.call_tool("search", query="Followup", live=True, source="pi", since="2025-01-01T00:00:00Z")
    assert hit["snippet"] == "[user] Followup"
    assert kernel.store.count_l1("pi") == 3
    for _ in range(2):
        assert kernel.act(target, "sync")["category"] == "idle"
        assert kernel.store.count_l1("pi") == 4
    bad = file.with_name("bad.jsonl")
    bad.write_text("private-malformed\n")
    failure = kernel.act(target, "sync")
    assert failure["category"] == "failed" and "private" not in failure["hint"]
    bad.unlink()
    assert kernel.act(target, "retry_downstream")["category"] == "idle"


def test_pi_web_counts_but_no_samples(library, tmp_path):
    kernel, root, _ = library
    kernel.act("pi", "import", {"path": str(root)})
    server = create_ui_server(port=0, home=tmp_path / "store")
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def read(path):
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/{path}") as response:
                return json.load(response)
        assert read("statistics")["totals"]["pi"] == {"Message": 3}
        for path in ("flow?type=Message", "samples?type=Message"):
            assert read(path) == read(path + "&source=pi") == []
        assert read("flow?type=Message&pipeline=pi-1&platform=CLI") == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
