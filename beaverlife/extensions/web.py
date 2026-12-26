"""One HTTPS page per connection, fetched directly or clipped in a browser."""

from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPException, HTTPSConnection
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import Document, L0Record
from beaverlife.extensions.snapshot import SnapshotSource, SnapshotTransform

MAX_BYTES = 8 * 1024 * 1024


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.body = []
        self.main = []
        self.in_title = self.in_main = False
        self.skip = None

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in ("script", "style", "template", "noscript", "svg", "nav", "aside"):
            self.skip = tag
        elif tag == "title":
            self.in_title = True
        elif tag == "main":
            self.in_main = True
        elif tag in ("br", "p", "div", "li", "section", "tr", "h1", "h2", "h3", "h4", "pre"):
            self.handle_data("\n")

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.skip = None
        elif tag == "title":
            self.in_title = False
        elif tag == "main":
            self.in_main = False

    def handle_data(self, data):
        if self.skip:
            return
        if self.in_title:
            self.title.append(data)
        elif self.in_main:
            self.main.append(data)
        else:
            self.body.append(data)


def _read(stream):
    raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise IngestionError("Page exceeds the 8 MiB limit.")
    return raw


def _download(url):
    parts = urlsplit(url)
    connection = HTTPSConnection(parts.hostname, parts.port, timeout=30)
    try:
        # Do not follow a redirect to an unrelated page or a sign-in wall.
        target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
        connection.request("GET", target, headers={"User-Agent": "Beaverlife/1.0", "Accept": "text/html"})
        with connection.getresponse() as response:
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise IngestionError("Expected an HTML page. Check the final URL or use browser mode.")
            return _read(response), response.headers.get_content_charset() or "utf-8"
    except (OSError, HTTPException, UnicodeError):
        raise IngestionError("Page download failed. Check the public HTTPS URL or use browser mode.") from None
    finally:
        connection.close()


def _extract(raw, metadata):
    if metadata["mode"] == "browser":
        try:
            clip = json.loads(raw.decode("utf-8"))
            if not isinstance(clip, dict) or set(clip) != {"url", "title", "text"}:
                raise ValueError
            for field in clip.values():
                if not isinstance(field, str):
                    raise ValueError
                field.encode("utf-8")
        except (ValueError, RecursionError):
            raise IngestionError("Pipe a UTF-8 JSON object with only url, title and text on stdin.") from None
        if clip["url"] != metadata["url"]:
            raise IngestionError("The browser URL does not match this page. Check for a login or redirect.")
        title, text = clip["title"], clip["text"]
    else:
        page = _Page()
        try:
            page.feed(raw.decode(metadata["charset"]))
            page.close()
        except (LookupError, ValueError):
            raise IngestionError("Cannot decode this page. Use browser mode.") from None
        title, text = "".join(page.title), "".join(page.main or page.body)
    title = " ".join(title.split())
    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    if not text or title.lower().startswith(("sign in", "log in", "linkedin login", "join linkedin", "just a moment...")):
        raise IngestionError("No readable page or sign-in required. Verify the page in a browser.")
    return title, text


class WebToL0(SnapshotSource):
    name = "web -> L0"
    input = "source:web"
    output = "L0:web"
    title = "Web Page"
    platform = "Web"
    group = "Document"
    steps = (
        StepSpec("ready", "Page URL"),
        StepSpec("read_page", "Read page"),
        StepSpec("validate_page", "Check content"),
        StepSpec("capture", "Save snapshot (L0)", ("done",)),
    )
    records_label = "Index page (L1)"
    next_step = "Provide the final HTTPS page URL."
    description = "Archive a single page as a searchable document, one connection per URL."
    options = {"url": "Final HTTPS page URL", "mode": "public (default) or browser (JSON on stdin)"}
    hint = "Supply -p url=... and optionally -p mode=browser to import a rendered page."

    def pipeline_title(self, state, data):
        if not data.get("url"):
            return self.title
        parts = urlsplit(data["url"])
        return parts.netloc + parts.path

    def _options(self, params):
        data = super()._options(params)
        if data.get("mode", "public") not in ("public", "browser"):
            raise IngestionError("Choose public or browser mode.")
        if "url" in data:
            url = data["url"]
            try:
                parts = urlsplit(url)
                if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                        or parts.port == 0 or "#" in url or "\\" in url or any(c.isspace() for c in url)):
                    raise ValueError
            except ValueError:
                raise IngestionError("Use a final HTTPS URL without credentials or fragments.") from None
        return data

    def connections_for(self, state, data):
        connections = super().connections_for(state, data)
        if data.get("url"):
            connections[0].next_step = ("Pipe the verified page text to import."
                                        if data.get("mode") == "browser" else "Import this public page.")
        return connections

    def describe_state(self, state, data, ctx):
        view = super().describe_state(state, data, ctx)
        if view.actions and data.get("url"):
            view.actions[0].params = {"mode": self.options["mode"]}
            view.hint = ("Pipe the verified page as JSON (url, title, text) on stdin."
                         if data.get("mode") == "browser" else "Fetch the public page or use -p mode=browser.")
        return view

    def act(self, ctx, state, action, params):
        url = ctx.data.get("url")
        if url and params.get("url", url) != url:
            raise IngestionError("Start a separate web pipeline for a different URL.")
        if not url and not params.get("url"):
            raise IngestionError("Supply -p url=... for this page.")
        return super().act(ctx, state, action, params)

    def capture(self, ctx: SourceContext) -> None:
        url = ctx.data["url"]
        mode = ctx.data.get("mode", "public")
        metadata = {"archive_kind": "page", "url": url, "mode": mode}
        ctx.transition("read_page")
        if mode == "browser":
            if sys.stdin.isatty():
                raise IngestionError("Pipe the verified browser snapshot on stdin.")
            raw = _read(sys.stdin.buffer)
            filename, mime = "page.json", "application/json"
        else:
            raw, metadata["charset"] = _download(url)
            filename, mime = "page.html", "text/html"
        ctx.transition("validate_page")
        title, text = _extract(raw, metadata)
        digest = sha256(json.dumps([title, text]).encode()).hexdigest()
        previous = next((r for r in reversed(ctx.l0_records()) if r.metadata["url"] == url), None)
        if previous and previous.ref not in ctx.pipeline_refs:
            raise IngestionError("This URL is already archived. Sync the original web pipeline instead.")
        if previous and previous.metadata["digest"] == digest:
            return
        # A return to an earlier revision is a new observation, even with identical bytes.
        metadata["digest"] = digest
        metadata["revision"] = url + "\n" + (previous.ref if previous else "")
        ctx.transition("capture")
        ctx.put_l0_bytes(raw, filename=filename, mime_type=mime, identity_key="revision", metadata=metadata)


class WebToL1(SnapshotTransform):
    name = "L0:web -> L1"
    input = "L0:web"

    def items(self, path: Path, record: L0Record):
        url = record.metadata["url"]
        title, text = _extract(path.read_bytes(), record.metadata)
        yield Document(id="web:" + sha256(url.encode()).hexdigest(), source="web", time=record.captured_at,
                       title=title or url, text=text, structure={"url": url}, provenance_refs=[record.ref])
