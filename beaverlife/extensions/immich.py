"""Read-only Immich timeline snapshots. Originals remain on the configured server."""

from datetime import datetime
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import Entity, L0Record, Media
from beaverlife.extensions.snapshot import SnapshotSource, SnapshotTransform

_ID = re.compile(r"[a-zA-Z0-9_-]+")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _Client:
    def __init__(self, ctx: SourceContext):
        url = ctx.credentials.get("url", "").strip().rstrip("/")
        self.key = ctx.credentials.get("api_key", "").strip()
        if not url or not self.key:
            raise IngestionError(ImmichToL0.hint)
        try:
            parts = urlsplit(url)
            if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                    or parts.query or parts.fragment):
                raise ValueError
        except ValueError:
            raise IngestionError("Set a trusted Immich server URL without credentials or query parameters.") from None
        self.url = url if url.endswith("/api") else url + "/api"
        self.server = sha256(self.url.encode()).hexdigest()[:16]
        self.opener = build_opener(_NoRedirect())

    def request(self, path, body=None, *, limit=None):
        headers = {"x-api-key": self.key}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        try:
            req = Request(self.url + path, headers=headers, data=data)
            with self.opener.open(req, timeout=30) as response:
                raw = response.read(limit + 1) if limit else response.read()
                if limit and len(raw) > limit:
                    raise IngestionError("Immich response exceeds the size limit.")
                return raw, response.headers.get_content_type()
        except HTTPError as exc:
            exc.close()
            raise IngestionError(f"Immich returned HTTP {exc.code}. Check the URL and API key permissions.") from None
        except (OSError, HTTPException, ValueError):
            raise IngestionError("Cannot reach Immich. Check the server URL and connection.") from None

    def assets(self):
        params = {"size": 250, "withExif": True, "withPeople": True, "visibility": "timeline"}
        seen = set()
        while True:
            raw, _ = self.request("/search/metadata", params, limit=32 * 1024 * 1024)
            try:
                page = json.loads(raw)["assets"]
                if not isinstance(page["items"], list):
                    raise ValueError
                for asset in page["items"]:
                    if (asset.get("isTrashed") or asset.get("isArchived") or asset.get("isDeleted")
                            or asset.get("visibility", "timeline") != "timeline"
                            or asset["type"] not in ("IMAGE", "VIDEO")):
                        continue
                    if not _ID.fullmatch(asset["id"]):
                        raise ValueError
                    _capture_time(asset)
                    yield asset
                params.pop("page", None)
                params.pop("cursor", None)
                if page.get("nextCursor"):
                    params["cursor"] = page["nextCursor"]
                    token = params["cursor"]
                elif page.get("nextPage"):
                    params["page"] = int(page["nextPage"])
                    token = params["page"]
                else:
                    return
                if token in seen:
                    raise IngestionError("Immich returned a repeated pagination token.")
                seen.add(token)
            except (AttributeError, KeyError, TypeError, ValueError):
                raise IngestionError("Invalid Immich metadata. Check the server version and response.") from None


def _capture_time(asset):
    # Immich encodes the photographer's wall clock as UTC in localDateTime.
    if asset.get("localDateTime"):
        return datetime.fromisoformat(asset["localDateTime"]).replace(tzinfo=None).isoformat()
    return datetime.fromisoformat(asset["fileCreatedAt"]).isoformat()


class ImmichToL0(SnapshotSource):
    name = "immich -> L0"
    input = "source:immich"
    output = "L0:immich"
    title = "Immich"
    icon = "photo"
    platform = "Web"
    group = "Media"
    description = "Index photos, videos, places and people from the Immich timeline. Originals stay on the server."
    steps = (
        StepSpec("ready", "Connect server"), StepSpec("fetch", "Read timeline"),
        StepSpec("capture", "Save metadata (L0)", ("done",)),
    )
    records_label = "Import media and people (L1)"
    hint = "Set the server URL and API key locally with `auth set immich url` and `auth set immich api_key`."
    next_step = hint

    def capture(self, ctx: SourceContext) -> None:
        client = _Client(ctx)
        ctx.transition("fetch")
        # Reconstruct the latest fingerprints from immutable deltas. Page shifts
        # must not re-archive an entire library when a new photo appears.
        known = {}
        previous = None
        for record in ctx.l0_records():
            if record.metadata["server"] != client.server:
                continue
            previous = record.ref
            with ctx.l0_blob_path(record).open("rb") as archive:
                next(archive)  # Snapshot header
                for line in archive:
                    known[json.loads(line)["id"]] = sha256(line).digest()

        with TemporaryDirectory(dir=ctx.staging_dir) as folder:
            path = Path(folder) / "assets.ndjson"
            scanned = changed = 0
            with path.open("wb") as out:
                out.write(json.dumps({"server": client.server, "previous": previous}).encode() + b"\n")
                for asset in client.assets():
                    scanned += 1
                    line = json.dumps(asset, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
                    digest = sha256(line).digest()
                    if known.get(asset["id"]) != digest:
                        known[asset["id"]] = digest
                        out.write(line)
                        changed += 1
            ctx.transition("capture")
            if changed:
                ctx.put_l0_file(path, mime_type="application/x-ndjson",
                                metadata={"archive_kind": "metadata", "server": client.server})
            ctx.data["stats"] = {"scanned": scanned, "changed": changed}

    def read_blob(self, ctx, record, inner_path=None):
        asset_id, _, variant = (inner_path or "").partition("/")
        if not _ID.fullmatch(asset_id) or variant not in ("", "thumbnail"):
            raise IngestionError("Invalid Immich asset reference.")
        client = _Client(ctx)
        if record.metadata["server"] != client.server:
            raise IngestionError("Restore the original Immich server URL to load this asset.")
        if variant:
            return client.request(f"/assets/{asset_id}/thumbnail?size=thumbnail", limit=8 * 1024 * 1024)
        return client.request(f"/assets/{asset_id}/original")


class ImmichToL1(SnapshotTransform):
    name = "L0:immich -> L1"
    input = "L0:immich"

    def items(self, path: Path, record: L0Record):
        prefix = f"immich:{record.metadata['server']}:"
        with path.open("rb") as archive:
            next(archive)
            for line in archive:
                asset = json.loads(line)
                exif = asset.get("exifInfo") or {}
                entities = []
                for person in asset.get("people") or []:
                    if not person.get("id") or person.get("isHidden"):
                        continue
                    key = prefix + "person:" + person["id"]
                    entities.append(key)
                    yield Entity(id=key, source="immich", name=(person.get("name") or "").strip() or "Unnamed person",
                                 account=person["id"], provenance_refs=[record.ref])
                place = ", ".join(dict.fromkeys(exif[k] for k in ("city", "state", "country") if exif.get(k)))
                filename = asset.get("originalFileName", "")
                yield Media(
                    id=prefix + asset["id"], source="immich", time=_capture_time(asset),
                    external_ref=f"{record.ref}#{asset['id']}", caption=exif.get("description") or filename,
                    place=place or None, mime_type=asset.get("originalMimeType"), provenance_refs=[record.ref],
                    metadata={"entities": entities, "filename": filename, "kind": asset["type"],
                              "latitude": exif.get("latitude"), "longitude": exif.get("longitude")},
                )
