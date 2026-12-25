"""Public RSS 2.0 and Atom feeds, preserved as their original XML."""

from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import Document, L0Record
from beaverlife.extensions.snapshot import SnapshotSource, SnapshotTransform, html_text, timestamp

MAX_BYTES = 16 * 1024 * 1024


def _feed(raw: bytes):
    try:
        root = ET.fromstring(raw)
    except (ET.ParseError, LookupError, ValueError):
        raise IngestionError("Invalid feed XML.") from None
    if root.tag == "rss" and root.find("channel") is not None:
        return root.findall("channel/item")
    if root.tag == "{http://www.w3.org/2005/Atom}feed":
        return root.findall("{*}entry")
    raise IngestionError("Expected an RSS 2.0 or Atom feed.")


class RssToL0(SnapshotSource):
    name = "rss -> L0"
    input = "source:rss"
    output = "L0:rss"
    version = "1.1.0"
    title = "RSS"
    platform = "Web"
    steps = (
        StepSpec("ready", "Feed URL"),
        StepSpec("fetch_feed", "Fetch feed"),
        StepSpec("validate_feed", "Check entries"),
        StepSpec("capture", "Save XML (L0)", ("done",)),
    )
    records_label = "Import articles (L1)"
    next_step = "Provide a public RSS or Atom feed URL."
    group = "Document"
    description = "Archive entries from public RSS or Atom feeds, one connection per URL."
    options = {"url": "Public HTTPS feed URL, required on first import"}
    hint = "Supply a feed URL with -p url=... on start or import. Start a separate pipeline for each feed."

    def connections_for(self, state, data):
        connections = super().connections_for(state, data)
        if data.get("url"):
            connections[0].next_step = "Import the latest entries from this feed."
        return connections

    def pipeline_title(self, state, data):
        if not data.get("url"):
            return self.title
        parts = urlsplit(data["url"])
        return parts.netloc + parts.path

    def _options(self, params):
        data = super()._options(params)
        if "url" not in data:
            return data
        parts = urlsplit(data["url"])
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise IngestionError("Use a public HTTPS feed without credentials.")
        return data

    def describe_state(self, state, data, ctx):
        view = super().describe_state(state, data, ctx)
        if data.get("url"):
            if state == "ready":
                view.hint = "Run import to archive this feed."
            elif state == "done":
                view.actions[0].params = {}
        elif state == "done":
            view.hint = "Bind the original archive URL once with sync -p url=..."
        return view

    def act(self, ctx, state, action, params):
        url = ctx.data.get("url")
        if state == "done" and url and params.get("url", url) != url:
            raise IngestionError("Start a new RSS pipeline for a different URL.")
        if not url and not params.get("url"):
            raise IngestionError("A public HTTPS feed URL is required. Supply -p url=...")
        return super().act(ctx, state, action, params)

    def capture(self, ctx: SourceContext) -> None:
        url = ctx.data["url"]
        ctx.transition("fetch_feed")
        try:
            with urlopen(Request(url, headers={"User-Agent": "Beaverlife/1.0"}), timeout=30) as response:
                raw = response.read(MAX_BYTES + 1)
        except OSError:
            raise IngestionError("Feed download failed. Check the public URL and network.") from None
        if len(raw) > MAX_BYTES:
            raise IngestionError("Feed exceeds the 16 MiB limit.")
        ctx.transition("validate_feed")
        entries = _feed(raw)
        if not entries:
            raise IngestionError("Feed contains no entries.")
        digest = sha256(raw).hexdigest()
        if ctx.data.get("stats", {}).get("digest") == digest:
            return
        ctx.transition("capture")
        ctx.put_l0_bytes(raw, filename="feed.xml", mime_type="application/xml", identity_key="url",
                         metadata={"archive_kind": "feed", "url": url})
        ctx.data["stats"] = {"entries": len(entries), "digest": digest}


class RssToL1(SnapshotTransform):
    name = "L0:rss -> L1"
    input = "L0:rss"

    def items(self, path: Path, record: L0Record):
        url = record.metadata["url"]
        for entry in _feed(path.read_bytes()):
            def field(name):
                return entry.findtext("{*}" + name, "").strip()

            link = field("link") or next((e.get("href") for e in entry.findall("{*}link")
                                          if e.get("rel", "alternate") == "alternate"), "")
            title = field("title")
            date = field("pubDate") or field("published") or field("updated")
            content = field("encoded") or field("content") or field("description") or field("summary")
            key = field("guid") or field("id") or link or f"{title}\n{date}\n{content}"
            digest = sha256(f"{url}\n{key}".encode()).hexdigest()
            yield Document(
                id=f"rss:{digest}", source="rss", time=timestamp(date, record.captured_at),
                title=title, text=html_text(content), structure={"url": link},
                metadata={"feed": url, "author": field("author") or field("author/{*}name")},
                provenance_refs=[record.ref],
            )
