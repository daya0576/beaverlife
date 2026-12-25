"""Exercise the complete snapshot, retrieval and read-only UI against a local fixture."""

from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from beaverlife.core.kernel import Kernel
from beaverlife.extensions import register_builtin_extensions
from beaverlife.ui import create_ui_server


@contextmanager
def serve(server):
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@pytest.fixture
def library(tmp_path):
    photo = {
        "id": "first", "type": "IMAGE", "originalFileName": "bridge.jpg", "originalMimeType": "image/jpeg",
        "fileCreatedAt": "2024-02-28T17:00:00Z", "localDateTime": "2024-02-29T01:00:00.000Z",
        "people": [{"id": "person-1", "name": "Taylor"}], "exifInfo": {"city": "London"},
    }
    video = {"id": "second", "type": "VIDEO", "fileCreatedAt": "2023-03-01T00:00:00Z"}
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, body, mime):
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            assert self.headers["x-api-key"] == "test-key"
            assert self.path == "/api/search/metadata"
            params = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(params)
            assert params["withPeople"] and params["withExif"] and params["visibility"] == "timeline"
            if "page" in params:
                assert params["page"] == 2
                page = {"items": [dict(photo, id="deleted", isTrashed=True)], "nextCursor": "next"}
            elif "cursor" in params:
                assert params["cursor"] == "next"
                page = {"items": [video], "nextPage": None}
            else:
                page = {"items": [photo, dict(photo, id="private", visibility="locked")], "nextPage": "2"}
            self.reply(json.dumps({"assets": page}).encode(), "application/json")

        def do_GET(self):
            assert self.headers["x-api-key"] == "test-key"
            calls.append(self.path)
            assert self.path == "/api/assets/first/original"
            self.reply(b"full", "image/jpeg")

    with serve(ThreadingHTTPServer(("127.0.0.1", 0), Handler)) as url, closing(Kernel(tmp_path)) as kernel:
        register_builtin_extensions(kernel)
        kernel.credentials.set("immich", "url", url + "/api/")
        kernel.credentials.set("immich", "api_key", "test-key")
        yield kernel, photo, calls


def test_metadata_deltas_and_binary_retrieval(library):
    kernel, photo, calls = library
    result = kernel.act("immich", "import")
    assert result["category"] == "idle" and result["l0_count"] == 1
    assert "test-key" not in json.dumps(result)
    assert kernel.store.count_l1_by_type("immich") == {"Media": 2, "Entity": 1}
    assert len(calls) == 3
    record, = kernel.store.list_l0("immich")
    archive = kernel.store.l0_blob_path(record).read_bytes()
    assert b"test-key" not in archive and b"private" not in archive
    assert kernel.act("immich", "sync")["l0_count"] == 1
    hit, = kernel.call_tool("search", query="London", entity="Taylor")
    assert hit["time"] == "2024-02-29T01:00:00"
    photo["exifInfo"]["description"] = "Sunrise"
    assert kernel.act("immich", "sync")["l0_count"] == 2
    assert kernel.call_tool("search", query="Sunrise")[0]["id"] == hit["id"]
    del photo["exifInfo"]["description"]
    assert kernel.act("immich", "sync")["l0_count"] == 3
    assert kernel.call_tool("get", id=hit["id"], cache_binary=False)["caption"] == "bridge.jpg"
    assert all(isinstance(call, dict) for call in calls)
    assert kernel.call_tool("get", id=hit["id"], include_binary=True, cache_binary=False)["binary"] == b"full"
    assert calls[-1] == "/api/assets/first/original"


def test_flow_details_use_processed_archives_without_downloading_originals(library):
    kernel, _, calls = library
    kernel.act("immich", "import")
    with serve(create_ui_server(port=0, home=kernel.home)) as base:
        path = base + "/api/flow?pipeline=immich-1&platform=Web&type="
        with urlopen(path + "Archive") as response:
            archive, = json.load(response)
            assert set(archive) == {"ref", "captured_at", "kind", "size_bytes"}
        with urlopen(path + "Media") as response:
            rows = json.load(response)
            assert len(rows) == 2
            assert all(archive["ref"] in row["provenance_refs"] for row in rows)
        for query in ("type=Archive", "type=Media&pipeline=immich-1", "type=Media&type=Message",
                      "type=Media&pipeline=immich-1&platform=other"):
            with pytest.raises(HTTPError) as err:
                urlopen(base + "/api/flow?" + query)
            assert err.value.code == 400
        assert len(calls) == 3


def test_statistics_only_exposes_counts(library):
    kernel, _, calls = library
    kernel.act("immich", "import")
    with serve(create_ui_server(port=0, home=kernel.home)) as base:
        with urlopen(base + "/api/statistics") as response:
            stats = json.load(response)
            assert stats["daily"]["immich"]["Media"]["2024-02-29"] == 1
            assert stats["totals"]["immich"] == {"Media": 2, "Entity": 1}
            assert "bridge.jpg" not in json.dumps(stats)
        with urlopen(base + "/api/statistics?pipeline=immich-1&platform=Web") as response:
            assert json.load(response) == stats
        with pytest.raises(HTTPError) as err:
            urlopen(base + "/api/statistics?pipeline=immich-1&platform=other")
        assert err.value.code == 400
        with urlopen(base + "/api/statistics/connections?day=2024-02-29") as response:
            row, = json.load(response)
            assert row == {"source": "immich", "pipeline_id": "immich-1", "title": "Immich",
                           "platform": "Web", "counts": {"Media": 1}}
        for suffix in ("", "?day=2023-02-29", "?day=2024-02-29&day=2024-03-01"):
            with pytest.raises(HTTPError) as err:
                urlopen(base + "/api/statistics/connections" + suffix)
            assert err.value.code == 400
        for path in ("timeline?day=2024-02-29", "thumbnail?id=immich:unknown"):
            with pytest.raises(HTTPError) as err:
                urlopen(base + "/api/" + path)
            assert err.value.code == 404
        assert len(calls) == 3


def test_missing_key_and_redirect_are_safe(tmp_path):
    paths = []

    class Redirect(BaseHTTPRequestHandler):
        def do_POST(self):
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/other")
            self.end_headers()

        def do_GET(self):
            paths.append(self.path)
            self.send_error(403)

    with serve(ThreadingHTTPServer(("127.0.0.1", 0), Redirect)) as url, closing(Kernel(tmp_path)) as kernel:
        register_builtin_extensions(kernel)
        assert kernel.act("immich", "import")["category"] == "failed"
        kernel.credentials.set("immich", "url", url)
        kernel.credentials.set("immich", "api_key", "test-key")
        kernel.act("immich", "resume")
        result = kernel.act("immich", "import")
        assert result["category"] == "failed" and "test-key" not in json.dumps(result)
        assert paths == ["/api/search/metadata"]
        assert kernel.store.count_l0("immich") == 0
