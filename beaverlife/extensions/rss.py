"""Public RSS 2.0 and Atom feeds, preserved as their original XML."""

from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

from beaverlife.core.extension import IngestionError, SourceContext
from beaverlife.core.models import Document, L0Record
from beaverlife.extensions.snapshot import SnapshotSource, SnapshotTransform, html_text, timestamp

DEFAULT_FEED = "https://changchen.me/atom.xml"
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
    title = "RSS Blog"
    group = "Document"
    description = "Archive published posts from a public RSS or Atom feed."
    options = {"url": f"Public HTTPS feed (default: {DEFAULT_FEED})"}
    hint = f"Run import to archive {DEFAULT_FEED}, or supply a public feed with -p url=..."

    def _options(self, params):
        data = super()._options(params)
        parts = urlsplit(data.get("url", DEFAULT_FEED))
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise IngestionError("Use a public HTTPS feed without credentials.")
        return data

    def capture(self, ctx: SourceContext) -> None:
        url = ctx.data.get("url", DEFAULT_FEED)
        try:
            with urlopen(Request(url, headers={"User-Agent": "Beaverlife/1.0"}), timeout=30) as response:
                raw = response.read(MAX_BYTES + 1)
        except OSError:
            raise IngestionError("Feed download failed. Check the public URL and network.") from None
        if len(raw) > MAX_BYTES:
            raise IngestionError("Feed exceeds the 16 MiB limit.")
        entries = _feed(raw)
        if not entries:
            raise IngestionError("Feed contains no posts.")
        ctx.data["stats"] = {"entries": len(entries)}
        ctx.put_l0_bytes(raw, filename="feed.xml", mime_type="application/xml",
                         metadata={"archive_kind": "feed", "url": url})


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
