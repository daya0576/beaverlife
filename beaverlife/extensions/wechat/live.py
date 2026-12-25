"""WeChat Live incremental desktop sync extension (wechat-live -> L0 -> L1)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import json
import mimetypes
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Any
import zipfile

from beaverlife.core.extension import (
    ActionSpec,
    IngestionError,
    SourceContext,
    SourceExtension,
    StateView,
    StepSpec,
    TransformContext,
    TransformExtension,
)
from beaverlife.core.models import L0Record
from beaverlife.extensions.wechat.to_l0 import (
    ALL_MANIFESTS,
    JSON_MANIFESTS,
    find_zip_member,
    validate_wechat_zip,
)
from beaverlife.extensions.wechat.to_l1 import (
    parse_wechat_json_records,
    parse_wechat_json_zip,
)

SQLITE_PLAIN_HEADER = b"SQLite format 3\x00"
HEX_KEY_RE = re.compile(r"^[0-9a-fA-F]{64}([0-9a-fA-F]{32})?$")
RESERVED_XWECHAT_DIRS = frozenset({"all_users", "Backup", "old_backup", "WMPF"})


def default_macos_xwechat_root() -> Path:
    return (
        Path.home()
        / "Library"
        / "Containers"
        / "com.tencent.xinWeChat"
        / "Data"
        / "Documents"
        / "xwechat_files"
    )


def _is_wechat_process_running() -> bool:
    try:
        proc = subprocess.run(
            ["pgrep", "-x", "WeChat"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except Exception:
        return False


@dataclass(slots=True)
class DesktopClientInfo:
    wechat_root: str
    account_dir: str
    message_dbs: int
    encrypted: bool
    latest_mtime: str
    process_running: bool


def inspect_desktop_wechat_client(wechat_dir: str | None = None) -> DesktopClientInfo:
    """Inspect macOS Desktop WeChat xwechat_files directory and message database shards."""
    root = Path(wechat_dir).expanduser().resolve() if wechat_dir else default_macos_xwechat_root()
    if not root.exists():
        raise IngestionError(
            f"Desktop WeChat data directory not found: {root}",
            sample={"root_exists": False},
        )

    candidates: list[tuple[float, Path, list[Path]]] = []
    if (root / "db_storage" / "message").is_dir():
        acct_dirs = [root]
    else:
        acct_dirs = [
            p
            for p in root.iterdir()
            if p.is_dir() and p.name not in RESERVED_XWECHAT_DIRS and not p.name.startswith(".")
        ]

    for acct in acct_dirs:
        msg_dir = acct / "db_storage" / "message"
        if not msg_dir.is_dir():
            continue
        dbs = sorted(
            p
            for p in msg_dir.glob("*.db")
            if p.name.startswith("message_") or p.name.startswith("biz_message_")
        )
        if not dbs:
            continue
        newest = max(p.stat().st_mtime for p in dbs)
        candidates.append((newest, acct, dbs))

    if not candidates:
        raise IngestionError(
            f"No logged-in WeChat account with db_storage/message/*.db found under {root}",
            sample={"root_exists": True, "account_candidates": 0},
        )

    candidates.sort(key=lambda item: item[0], reverse=True)
    newest_ts, chosen_acct, chosen_dbs = candidates[0]
    primary_db = next((p for p in chosen_dbs if p.name == "message_0.db"), chosen_dbs[0])
    header = primary_db.read_bytes()[:16] if primary_db.stat().st_size >= 16 else b""
    encrypted = header != SQLITE_PLAIN_HEADER

    return DesktopClientInfo(
        wechat_root=str(root),
        account_dir=chosen_acct.name,
        message_dbs=len(chosen_dbs),
        encrypted=encrypted,
        latest_mtime=datetime.fromtimestamp(newest_ts).isoformat(timespec="seconds"),
        process_running=_is_wechat_process_running(),
    )


def validate_live_sync_package(sync_path: str | Path) -> dict[str, Any]:
    """Validate an incremental WeChat live sync package (.zip, .json, or .jsonl)."""
    path = Path(sync_path).expanduser().resolve()
    if not path.is_file():
        raise IngestionError(
            f"Incremental sync file not found: {path}",
            sample={"file_exists": False},
        )

    if zipfile.is_zipfile(path):
        meta = validate_wechat_zip(path)
        meta["sync_format"] = "zip"
        return meta

    suffix = path.suffix.lower()
    if suffix not in {".json", ".jsonl"}:
        raise IngestionError(
            f"Unsupported live sync package format {path.suffix!r}; expected .zip, .json, or .jsonl",
            sample={"suffix": path.suffix},
        )

    try:
        text = path.read_text("utf-8")
    except UnicodeDecodeError as exc:
        raise IngestionError(
            f"{path.name} is not valid UTF-8",
            sample={"encoding_error": True},
        ) from exc

    records: list[Any] = []
    try:
        if suffix == ".jsonl":
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
        else:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and isinstance(parsed.get("messages"), list):
                records = parsed["messages"]
            elif isinstance(parsed, list):
                records = parsed
            else:
                raise IngestionError(
                    "JSON sync package must be a list or an object with a 'messages' list",
                    sample={"top_level_type": type(parsed).__name__},
                )
    except json.JSONDecodeError as exc:
        raise IngestionError(
            f"Invalid JSON in {path.name}: line {exc.lineno}",
            sample={"line": exc.lineno},
        ) from exc

    times: list[str] = []
    for idx, rec in enumerate(records[:10]):
        if not isinstance(rec, dict):
            raise IngestionError(
                f"Message entry #{idx} must be a JSON object",
                sample={"entry_index": idx, "entry_type": type(rec).__name__},
            )
        has_id = bool(rec.get("id") or rec.get("msg_id"))
        msg_time = str(rec.get("time") or rec.get("timestamp") or "").strip()
        if not (has_id and msg_time):
            raise IngestionError(
                "Message entry is missing required 'id' (or 'msg_id') and 'time' (or 'timestamp') fields",
                sample={"entry_index": idx, "present_keys": sorted(str(k) for k in rec.keys())[:12]},
            )
    for rec in records:
        if isinstance(rec, dict):
            t = str(rec.get("time") or rec.get("timestamp") or "").strip()
            if t:
                times.append(t)

    meta_out: dict[str, Any] = {
        "archive_kind": "json_sync",
        "sync_format": suffix.lstrip("."),
        "entry_count": len(records),
    }
    if times:
        meta_out["covered_from"] = min(times)
        meta_out["covered_until"] = max(times)
    return meta_out


class WechatLiveToL0(SourceExtension):
    """Multi-step state machine for ongoing incremental sync from a logged-in desktop WeChat client."""

    name = "wechat-live -> L0"
    input = "source:wechat-live"
    output = "L0:wechat-live"
    version = "0.1.0"
    title = "WeChat Live"
    description = "Ongoing incremental messages and contacts from a logged-in desktop WeChat client."
    icon = "wechat"
    group = "Message"
    initial_state = "await_desktop_login"
    steps = (
        StepSpec("await_desktop_login", "Desktop Login"),
        StepSpec("await_db_key", "Database Key"),
        StepSpec("await_sync", "Incremental Sync", states=("await_sync", "syncing")),
        StepSpec("done", "Synced"),
    )

    def describe_state(self, state: str, data: Mapping[str, Any], ctx: SourceContext) -> StateView:
        has_key = bool(ctx.credentials.get("db_key"))
        match state:
            case "await_desktop_login":
                return StateView(
                    category="waiting",
                    progress="1/3",
                    hint=(
                        "Ensure macOS Desktop WeChat is logged in locally, then call check_client "
                        "to verify xwechat_files databases. If an incremental sync file is already exported, "
                        "call skip_to_sync or import_sync directly."
                    ),
                    actions=[
                        ActionSpec(
                            name="check_client",
                            description="Inspect local macOS Desktop WeChat xwechat_files directory",
                            params={"wechat_dir": "Optional path to xwechat_files or account directory"},
                        ),
                        ActionSpec(
                            name="skip_to_sync",
                            description="Jump directly to step 3 when an incremental sync file is ready",
                            params={"sync_path": "Optional local path to incremental .jsonl/.json/.zip"},
                        ),
                        ActionSpec(
                            name="import_sync",
                            description="Directly import an incremental WeChat sync package (.jsonl, .json, or .zip)",
                            params={"sync_path": "Local path to incremental sync file"},
                        ),
                    ],
                )
            case "await_db_key":
                proc_note = "running" if data.get("process_running") else "offline on this host"
                key_note = (
                    "Credential db_key is stored; call verify_key to advance to incremental sync."
                    if has_key
                    else (
                        "Ask the user to store the local SQLCipher hex key out-of-band via "
                        "'beaverlife auth set wechat-live db_key' (never in chat), then call verify_key; "
                        "or call import_sync with a pre-decrypted incremental package."
                    )
                )
                return StateView(
                    category="waiting",
                    progress="2/3",
                    hint=(
                        f"Detected desktop WeChat account ({data.get('message_dbs', 0)} encrypted DB shards, "
                        f"updated {data.get('latest_mtime', '?')}, client {proc_note}). {key_note}"
                    ),
                    actions=[
                        ActionSpec(
                            name="verify_key",
                            description="Verify out-of-band db_key stored in local credentials",
                            params={},
                        ),
                        ActionSpec(
                            name="skip_to_sync",
                            description="Advance to step 3 for pre-decrypted incremental sync packages",
                            params={"sync_path": "Optional local path to incremental .jsonl/.json/.zip"},
                        ),
                        ActionSpec(
                            name="import_sync",
                            description="Import a pre-decrypted incremental sync package (.jsonl, .json, or .zip)",
                            params={"sync_path": "Local path to incremental sync file"},
                        ),
                        ActionSpec(
                            name="check_client",
                            description="Re-scan local Desktop WeChat directory",
                            params={"wechat_dir": "Optional path to xwechat_files or account directory"},
                        ),
                    ],
                )
            case "await_sync":
                staged = data.get("sync_path")
                staged_note = f" (staged: {staged})" if staged else ""
                return StateView(
                    category="waiting",
                    progress="3/3",
                    hint=(
                        f"Ready for incremental WeChat Live sync{staged_note}. "
                        "Call import_sync with sync_path to append new messages into L0 and update L1 and search."
                    ),
                    actions=[
                        ActionSpec(
                            name="import_sync",
                            description="Validate and store incremental sync package into L0 and L1",
                            params={"sync_path": "Local path to incremental .jsonl/.json/.zip"},
                        ),
                        ActionSpec(
                            name="check_client",
                            description="Re-check local Desktop WeChat client status",
                            params={"wechat_dir": "Optional path to xwechat_files or account directory"},
                        ),
                    ],
                )
            case "syncing":
                return StateView(
                    category="running",
                    progress="3/3",
                    hint="Appending incremental WeChat Live package into L0 and updating L1...",
                    actions=[],
                )
            case "done":
                until = data.get("covered_until")
                watermark = f", covered until {until}" if until else ""
                return StateView(
                    category="idle",
                    progress="3/3",
                    hint=f"WeChat Live synced ({data.get('last_l0_ref', 'ok')}{watermark}).",
                    actions=[
                        ActionSpec(
                            name="import_sync",
                            description="Append another incremental WeChat Live sync package",
                            params={"sync_path": "Local path to incremental .jsonl/.json/.zip"},
                        ),
                        ActionSpec(
                            name="skip_to_sync",
                            description="Prepare next incremental sync step",
                            params={"sync_path": "Optional local path to incremental sync file"},
                        ),
                        ActionSpec(
                            name="check_client",
                            description="Re-inspect local Desktop WeChat directory",
                            params={"wechat_dir": "Optional path to xwechat_files or account directory"},
                        ),
                    ],
                )
            case _:
                raise IngestionError(f"Unknown WeChat Live state: {state!r}")

    def act(self, ctx: SourceContext, state: str, action: str, params: Mapping[str, Any]) -> str:
        match (state, action):
            case ("await_desktop_login" | "await_db_key" | "await_sync" | "done", "check_client"):
                info = inspect_desktop_wechat_client(params.get("wechat_dir"))
                ctx.data.update(
                    wechat_root=info.wechat_root,
                    message_dbs=info.message_dbs,
                    encrypted=info.encrypted,
                    latest_mtime=info.latest_mtime,
                    process_running=info.process_running,
                )
                if not info.encrypted or bool(ctx.credentials.get("db_key")):
                    return "await_sync"
                return "await_db_key"

            case ("await_db_key", "verify_key"):
                raw_key = (ctx.credentials.get("db_key") or "").strip()
                if not raw_key:
                    raise IngestionError(
                        "Missing db_key credential; ask the user to run 'beaverlife auth set wechat-live db_key' locally",
                        sample={"has_db_key": False},
                    )
                cleaned = raw_key.removeprefix("0x").removeprefix("0X")
                if not HEX_KEY_RE.match(cleaned):
                    raise IngestionError(
                        "db_key must be a 64-char (32-byte key) or 96-char (key+salt) hex string",
                        sample={"has_db_key": True, "hex_length": len(cleaned)},
                    )
                ctx.data["key_verified"] = True
                return "await_sync"

            case ("await_desktop_login" | "await_db_key" | "done", "skip_to_sync"):
                maybe_sync = params.get("sync_path")
                if isinstance(maybe_sync, str) and maybe_sync.strip():
                    ctx.data["sync_path"] = str(Path(maybe_sync).expanduser().resolve())
                return "await_sync"

            case ("await_desktop_login" | "await_db_key" | "await_sync" | "done", "import_sync"):
                sync_path = params.get("sync_path") or ctx.data.get("sync_path")
                if not sync_path or not isinstance(sync_path, str):
                    raise IngestionError(
                        "import_sync requires a non-empty 'sync_path' parameter",
                        sample={"missing_param": "sync_path"},
                    )
                meta = validate_live_sync_package(sync_path)
                ctx.transition("syncing")
                mime = "application/zip" if meta.get("sync_format") == "zip" else "application/json"
                l0 = ctx.put_l0_file(sync_path, mime_type=mime, metadata=meta)
                ctx.data["last_l0_ref"] = l0.ref
                ctx.data["last_entry_count"] = meta.get("entry_count", 0)
                if meta.get("covered_until"):
                    ctx.data["covered_until"] = meta["covered_until"]
                ctx.data.pop("sync_path", None)
                return "done"

            case _:
                raise IngestionError(f"Unsupported transition ({state!r}, {action!r})")

    def read_blob(
        self,
        ctx: SourceContext,
        record: L0Record,
        inner_path: str | None = None,
    ) -> tuple[bytes, str]:
        blob_path = ctx.l0_blob_path(record)
        if blob_path is None or not blob_path.is_file():
            raise IngestionError(f"L0 sync blob missing on disk for {record.ref}")
        if inner_path is None:
            return blob_path.read_bytes(), record.mime_type or "application/octet-stream"
        if not zipfile.is_zipfile(blob_path):
            raise IngestionError(f"L0 record {record.ref} is not a ZIP archive containing {inner_path!r}")

        norm = PurePosixPath(inner_path.lstrip("/"))
        if ".." in norm.parts:
            raise IngestionError("Path traversal in archive inner_path is forbidden")
        rel = norm.as_posix()
        with zipfile.ZipFile(blob_path, "r") as zf:
            names = set(zf.namelist())
            chosen: str | None = None
            if rel in names:
                chosen = rel
            else:
                _, prefix = find_zip_member(zf, ALL_MANIFESTS)
                if prefix and f"{prefix}{rel}" in names:
                    chosen = f"{prefix}{rel}"
            if chosen is None:
                raise IngestionError(
                    f"Attachment {rel!r} not found inside {record.ref}",
                    sample={"requested_inner_path": PurePosixPath(rel).name},
                )
            return zf.read(chosen), mimetypes.guess_type(rel)[0] or "application/octet-stream"


class WechatLiveToL1(TransformExtension):
    """Normalize L0:wechat-live incremental sync packages into canonical primitives."""

    name = "L0:wechat-live -> L1"
    input = "L0:wechat-live"
    output = "L1"
    version = "0.1.0"

    def run(self, ctx: TransformContext) -> None:
        for l0 in ctx.l0_records():
            blob_path = ctx.l0_blob_path(l0)
            if blob_path is None or not blob_path.is_file():
                raise IngestionError(f"Missing L0 sync package for {l0.ref}")

            if zipfile.is_zipfile(blob_path):
                with zipfile.ZipFile(blob_path, "r") as zf:
                    msg_member, _ = find_zip_member(zf, JSON_MANIFESTS)
                    if msg_member is None:
                        raise IngestionError(
                            f"Live sync archive {l0.ref} must contain messages.json or messages.jsonl"
                        )
                    parse_wechat_json_zip(ctx, l0, zf, source="wechat-live")
                continue

            text = blob_path.read_text("utf-8")
            raw_contacts: list[Any] = []
            if (l0.filename or "").lower().endswith(".jsonl") or l0.metadata.get("sync_format") == "jsonl":
                records = [json.loads(line) for line in text.splitlines() if line.strip()]
            else:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    records = parsed.get("messages", [])
                    if isinstance(parsed.get("contacts"), list):
                        raw_contacts = parsed["contacts"]
                else:
                    records = parsed
            if not isinstance(records, list):
                raise IngestionError(f"Sync package {l0.ref} did not decode to a message list")
            parse_wechat_json_records(
                ctx,
                l0,
                records,
                raw_contacts=raw_contacts,
                source="wechat-live",
            )
