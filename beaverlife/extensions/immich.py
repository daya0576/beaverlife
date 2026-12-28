"""Read the visible Immich timeline. Originals remain on the configured server."""

from datetime import datetime, timedelta
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from beaverlife.core.extension import IngestionError, SourceContext, StepSpec
from beaverlife.core.models import Entity, L0Record, Media
from beaverlife.extensions.reference import ReferenceSource, ReferenceTransform

_ID = re.compile(r"[a-zA-Z0-9_-]+")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _Client:
    search_path = "/search/metadata"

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

    def assets(self, query=None, *, size=250):
        params = {"size": size, "withExif": True, "withPeople": True, "visibility": "timeline"}
        if query and query.id:
            prefix = f"immich:{self.server}:"
            asset_id = query.id.removeprefix(prefix)
            if not query.id.startswith(prefix) or not _ID.fullmatch(asset_id):
                return
            params["id"] = asset_id
        elif query:
            # The API filters UTC capture instants; L1 preserves the photographer's
            # wall clock. Allow for timezone differences and filter exactly in Search.
            margin = timedelta(days=2)
            params["takenAfter"] = (query.since - margin).isoformat()
            params["takenBefore"] = (query.until + margin).isoformat()
        seen = set()
        while True:
            raw, _ = self.request(self.search_path, params, limit=32 * 1024 * 1024)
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
                    if "id" in params and asset["id"] != params["id"]:
                        raise IngestionError("Immich did not honor the requested asset ID.")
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


class ImmichToL0(ReferenceSource):
    name = "immich -> L0"
    input = "source:immich"
    output = "L0:immich"
    title = "Immich"
    icon = "photo"
    platform = "Web"
    group = "Media"
    description = "Index photos, videos, places and people from the Immich timeline. Originals stay on the server."
    steps = (
        StepSpec("ready", "Connect server"), StepSpec("fetch", "Check timeline"),
        StepSpec("capture", "Reference timeline (L0)", ("done",)),
    )
    records_label = "Import media and people (L1)"
    hint = "Set the server URL and API key locally with `auth set immich url` and `auth set immich api_key`."
    next_step = hint

    def capture(self, ctx: SourceContext) -> None:
        client = _Client(ctx)
        ctx.transition("fetch")
        if any(r.metadata.get("server") != client.server for r in ctx.l0_records() if r.ref in ctx.pipeline_refs):
            raise IngestionError("Restore the configured Immich server before syncing.")
        if not any(r.external_uri for r in ctx.l0_records() if r.ref in ctx.pipeline_refs):
            next(client.assets(size=1), None)
        uri = f"immich://{client.server}/timeline"
        ctx.transition("capture")
        ctx.put_l0_external(uri, sha256(uri.encode()).hexdigest(),
                            metadata={"archive_kind": "reference", "server": client.server})

    def reference_label(self, record):
        return "Immich timeline"

    def _reference_client(self, ctx, record):
        client = _Client(ctx)
        if record.external_uri != f"immich://{client.server}/timeline":
            raise IngestionError("Restore the configured Immich server before reading this timeline.")
        return client

    def reference_location(self, ctx, record):
        try:
            client = self._reference_client(ctx, record)
        except IngestionError:
            return None
        endpoint = urlsplit(client.url + client.search_path)
        return endpoint.netloc, endpoint.path

    def open_reference(self, ctx, record, query):
        return self._reference_client(ctx, record).assets(query)

    def read_blob(self, ctx, record, inner_path=None):
        asset_id = inner_path or ""
        if not _ID.fullmatch(asset_id):
            raise IngestionError("Invalid Immich asset reference.")
        client = _Client(ctx)
        if record.metadata["server"] != client.server:
            raise IngestionError("Restore the original Immich server URL to load this asset.")
        return client.request(f"/assets/{asset_id}/original")


class ImmichToL1(ReferenceTransform):
    name = "L0:immich -> L1"
    input = "L0:immich"

    def items(self, path: Path, record: L0Record):
        with path.open("rb") as archive:
            next(archive)
            for line in archive:
                yield from self._items(json.loads(line), record)

    def read(self, assets, record, *, state=None, query=None, ctx=None):
        scanned = changed = 0
        for asset in assets:
            scanned += 1
            if state is not None:
                line = json.dumps(asset, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
                digest = sha256(line.encode()).hexdigest()
                if state.get(asset["id"]) == digest:
                    continue
                state[asset["id"]] = digest
                changed += 1
            yield from self._items(asset, record)
        if state is not None:
            ctx.stats = {"scanned": scanned, "changed": changed}

    @staticmethod
    def _items(asset, record):
        prefix = f"immich:{record.metadata['server']}:"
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
