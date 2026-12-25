"""WeChat source -> L0 extension with persisted multi-step iPhone backup & zip state machine."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import json
import mimetypes
from pathlib import Path, PurePosixPath
import plistlib
import shutil
import sqlite3
import tempfile
import time
from typing import Any
from urllib.parse import quote
import zipfile

from beaverlife.core.extension import (
    ActionSpec,
    ConnectionSpec,
    IngestionError,
    SourceContext,
    SourceExtension,
    StateView,
    StepSpec,
)
from beaverlife.core.models import L0Record

IOS_WECHAT_MANIFEST = "ios_wechat_manifest.json"
IOS_BACKUP_MANIFEST_DB = "Manifest.db"
JSON_MANIFESTS = ("messages.json", "messages.jsonl")
ALL_MANIFESTS = (*JSON_MANIFESTS, IOS_WECHAT_MANIFEST, IOS_BACKUP_MANIFEST_DB)


def default_ios_backup_root() -> Path:
    return Path.home() / "Library" / "Application Support" / "MobileSync" / "Backup"


@dataclass(slots=True)
class BackupInfo:
    backup_path: str
    device_name: str
    ios_version: str
    backup_time: str
    wechat_files: int
    message_dbs: int


def _is_backup_folder(path: Path) -> bool:
    return any((path / name).is_file() for name in ("Manifest.plist", "Info.plist", "Status.plist"))


def _read_plist(path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        loaded = plistlib.load(handle)
    return loaded if isinstance(loaded, dict) else {}


def _candidate_rank(path: Path) -> tuple[int, float]:
    """Rank finalized backups with Manifest.plist above stale uploading snapshots."""
    has_manifest = (path / "Manifest.plist").is_file()
    status_path = path / "Status.plist"
    finished = False
    if status_path.is_file():
        try:
            st = _read_plist(status_path).get("SnapshotState")
            finished = st == "finished"
        except Exception:
            finished = False
    elif has_manifest:
        finished = True
    tier = 2 if (finished and has_manifest) else (1 if has_manifest else 0)
    return tier, path.stat().st_mtime


def _manifest_has_flags_column(conn: sqlite3.Connection) -> bool:
    cols = {str(row[1]) for row in conn.execute("PRAGMA table_info(Files)").fetchall()}
    return "flags" in cols


def inspect_ios_wechat_backup(backup_dir: str | None = None) -> BackupInfo:
    """Verify an unencrypted macOS Finder/iTunes iPhone backup containing WeChat data."""
    root = Path(backup_dir).expanduser().resolve() if backup_dir else default_ios_backup_root()
    if not root.exists():
        raise IngestionError(
            f"Backup directory does not exist: {root}",
            sample={"root_exists": False},
        )

    if root.is_dir() and _is_backup_folder(root):
        target = root
    else:
        candidates = [p for p in root.iterdir() if p.is_dir() and _is_backup_folder(p)]
        if not candidates:
            raise IngestionError(
                f"No iPhone backup folders found under {root}",
                sample={"root_exists": True, "candidate_count": 0},
            )
        candidates.sort(key=_candidate_rank, reverse=True)
        target = candidates[0]

    status_path = target / "Status.plist"
    manifest_plist_path = target / "Manifest.plist"
    manifest_db_path = target / "Manifest.db"
    info_plist_path = target / "Info.plist"

    snapshot_state: str | None = None
    if status_path.is_file():
        status_data = _read_plist(status_path)
        raw_state = status_data.get("SnapshotState")
        snapshot_state = str(raw_state) if raw_state is not None else None
        if snapshot_state and snapshot_state != "finished":
            raise IngestionError(
                f"iPhone backup is incomplete (SnapshotState={snapshot_state!r}); wait for Finder backup to finish",
                sample={
                    "snapshot_state": snapshot_state,
                    "has_manifest_plist": manifest_plist_path.is_file(),
                },
            )

    if not manifest_plist_path.is_file():
        raise IngestionError(
            "iPhone backup is missing Manifest.plist (backup incomplete or corrupted)",
            sample={
                "snapshot_state": snapshot_state,
                "has_status_plist": status_path.is_file(),
                "has_manifest_plist": False,
            },
        )

    manifest_data = _read_plist(manifest_plist_path)
    if bool(manifest_data.get("IsEncrypted", False)):
        raise IngestionError(
            "iPhone backup is encrypted; create an unencrypted local backup in Finder, "
            "or export a decrypted WeChat zip via an external exporter and call import_zip",
            sample={
                "is_encrypted": True,
                "has_manifest_db": manifest_db_path.is_file(),
            },
        )

    if not manifest_db_path.is_file():
        raise IngestionError(
            "iPhone backup is missing Manifest.db",
            sample={"is_encrypted": False, "has_manifest_db": False},
        )

    ro_uri = f"file:{quote(str(manifest_db_path))}?mode=ro"
    conn = sqlite3.connect(ro_uri, uri=True)
    try:
        flag_clause = " AND flags = 1" if _manifest_has_flags_column(conn) else ""
        wechat_files = int(
            conn.execute(
                f"SELECT COUNT(*) FROM Files WHERE domain = 'AppDomain-com.tencent.xin'{flag_clause}"
            ).fetchone()[0]
        )
        message_dbs = int(
            conn.execute(
                f"SELECT COUNT(*) FROM Files WHERE domain = 'AppDomain-com.tencent.xin'{flag_clause} "
                "AND (relativePath LIKE '%/DB/message_%.sqlite' OR relativePath LIKE '%/DB/MM.sqlite')"
            ).fetchone()[0]
        )
    except sqlite3.Error as exc:
        raise IngestionError(
            f"Unable to read Manifest.db Files table: {exc}",
            sample={"sqlite_error": type(exc).__name__},
        ) from exc
    finally:
        conn.close()

    if wechat_files == 0:
        raise IngestionError(
            "iPhone backup does not contain WeChat app data (AppDomain-com.tencent.xin)",
            sample={"wechat_files": 0, "message_dbs": 0},
        )

    device_name = "iPhone"
    ios_version = "unknown"
    backup_time = datetime.fromtimestamp(target.stat().st_mtime).isoformat(timespec="seconds")
    if info_plist_path.is_file():
        info_data = _read_plist(info_plist_path)
        device_name = str(info_data.get("Device Name") or device_name)
        ios_version = str(info_data.get("Product Version") or ios_version)
        last_dt = info_data.get("Last Backup Date")
        if isinstance(last_dt, datetime):
            backup_time = last_dt.isoformat(timespec="seconds")

    return BackupInfo(
        backup_path=str(target),
        device_name=device_name,
        ios_version=ios_version,
        backup_time=backup_time,
        wechat_files=wechat_files,
        message_dbs=message_dbs,
    )


def _should_pack_relative_path(rel_path: str, *, include_media: bool) -> bool:
    if not rel_path.startswith("Documents/"):
        return False
    parts = PurePosixPath(rel_path).parts
    # Expect Documents/<32hex_account>/...
    if len(parts) < 3:
        return False
    acct = parts[1]
    if acct == "MMappedKV" or len(acct) < 8:
        return False
    sub = parts[2]
    name = parts[-1]
    if sub == "DB":
        return (
            name.startswith("MM.sqlite")
            or name.startswith("message_")
            or name.startswith("WCDB_Contact.sqlite")
        )
    if include_media and sub in {"Img", "Audio", "Video", "OpenData"}:
        return True
    return False


def export_ios_wechat_backup_to_zip(
    backup_path: str | Path,
    dest_zip: Path,
    *,
    include_media: bool = False,
) -> dict[str, Any]:
    """Package WeChat databases (including WAL/SHM) and optional media from an iOS backup into a zip."""
    info = inspect_ios_wechat_backup(str(backup_path))
    target = Path(info.backup_path)
    manifest_db_path = target / "Manifest.db"

    ro_uri = f"file:{quote(str(manifest_db_path))}?mode=ro"
    conn = sqlite3.connect(ro_uri, uri=True)
    try:
        flag_clause = " AND flags = 1" if _manifest_has_flags_column(conn) else ""
        rows = conn.execute(
            f"SELECT fileID, relativePath FROM Files WHERE domain = 'AppDomain-com.tencent.xin'{flag_clause}"
        ).fetchall()
    finally:
        conn.close()

    selected: list[tuple[str, str, Path]] = []
    for file_id, rel_path in rows:
        fid = str(file_id or "").strip()
        rel = str(rel_path or "").strip()
        if len(fid) < 3 or not _should_pack_relative_path(rel, include_media=include_media):
            continue
        raw_file = target / fid[:2] / fid
        if raw_file.is_file():
            selected.append((fid, rel, raw_file))

    db_count = sum(
        1
        for _, rel, _ in selected
        if rel.endswith(".sqlite") and ("/DB/MM.sqlite" in rel or "/DB/message_" in rel)
    )
    if db_count == 0:
        raise IngestionError(
            "No readable MM.sqlite or message_*.sqlite files found in iPhone backup",
            sample={"matched_files": len(selected), "db_count": 0},
        )

    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    manifest_payload = {
        "format": "ios_wechat_backup_v1",
        "backup_time": info.backup_time,
        "ios_version": info.ios_version,
        "include_media": include_media,
        "file_count": len(selected),
        "db_count": db_count,
    }
    with zipfile.ZipFile(dest_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(IOS_WECHAT_MANIFEST, json.dumps(manifest_payload, indent=2))
        for _, rel, src_file in selected:
            zf.write(src_file, arcname=rel)

    return manifest_payload


def find_zip_member(zf: zipfile.ZipFile, target_names: tuple[str, ...]) -> tuple[str | None, str]:
    """Locate a manifest file at archive root or under a single top-level directory."""
    names = [n for n in zf.namelist() if not n.endswith("/") and not n.startswith("__MACOSX/")]
    name_set = set(names)
    for target in target_names:
        if target in name_set:
            return target, ""

    top_dirs = {PurePosixPath(n).parts[0] for n in names if len(PurePosixPath(n).parts) > 1}
    if len(top_dirs) == 1:
        top = next(iter(top_dirs))
        for target in target_names:
            candidate = f"{top}/{target}"
            if candidate in name_set:
                return candidate, f"{top}/"
    return None, ""


def validate_wechat_zip(zip_path: str | Path) -> dict[str, Any]:
    """Validate exported WeChat zip archive structure before writing to append-only L0."""
    path = Path(zip_path).expanduser().resolve()
    if not path.is_file():
        raise IngestionError(
            f"Exported zip file not found: {path}",
            sample={"file_exists": False},
        )
    if not zipfile.is_zipfile(path):
        raise IngestionError(
            f"File is not a valid ZIP archive: {path.name}",
            sample={"file_exists": True, "is_zip": False, "suffix": path.suffix},
        )

    with zipfile.ZipFile(path, "r") as zf:
        all_files = [n for n in zf.namelist() if not n.endswith("/") and not n.startswith("__MACOSX/")]

        ios_member, ios_prefix = find_zip_member(zf, (IOS_WECHAT_MANIFEST,))
        if ios_member is not None:
            meta = json.loads(zf.read(ios_member).decode("utf-8"))
            sqlite_entries = [
                n for n in all_files if n.endswith(".sqlite") and ("/DB/MM.sqlite" in n or "/DB/message_" in n)
            ]
            if not sqlite_entries:
                raise IngestionError(
                    "iOS WeChat archive contains no MM.sqlite or message_*.sqlite databases",
                    sample={"entry_count": len(all_files), "sqlite_count": 0},
                )
            return {
                "archive_kind": "ios_backup",
                "manifest_member": ios_member,
                "archive_prefix": ios_prefix,
                "entry_count": len(all_files),
                "backup_time": meta.get("backup_time"),
            }

        man_db_member, man_db_prefix = find_zip_member(zf, (IOS_BACKUP_MANIFEST_DB,))
        if man_db_member is not None:
            file_set = set(all_files)
            with tempfile.TemporaryDirectory() as tmp_dir:
                man_path = Path(tmp_dir) / "Manifest.db"
                with zf.open(man_db_member) as src_f, man_path.open("wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f)
                ro_uri = f"file:{quote(str(man_path))}?mode=ro"
                conn = sqlite3.connect(ro_uri, uri=True)
                try:
                    flag_clause = " AND flags = 1" if _manifest_has_flags_column(conn) else ""
                    db_rows = conn.execute(
                        f"SELECT fileID, relativePath FROM Files WHERE domain = 'AppDomain-com.tencent.xin'{flag_clause} "
                        "AND (relativePath LIKE '%/DB/MM.sqlite' OR relativePath LIKE '%/DB/message_%.sqlite')"
                    ).fetchall()
                except sqlite3.Error as exc:
                    raise IngestionError(
                        f"Unable to query Manifest.db inside zip archive: {exc}",
                        sample={"sqlite_error": type(exc).__name__},
                    ) from exc
                finally:
                    conn.close()

            present_dbs = [
                rel
                for fid, rel in db_rows
                if isinstance(fid, str)
                and len(fid) >= 3
                and isinstance(rel, str)
                and rel.endswith(".sqlite")
                and f"{man_db_prefix}{fid[:2]}/{fid}" in file_set
            ]
            if not present_dbs:
                raise IngestionError(
                    "iOS Manifest.db archive contains no MM.sqlite or message_*.sqlite shards",
                    sample={"entry_count": len(all_files), "manifest_db_rows": len(db_rows), "sqlite_count": 0},
                )

            result_meta: dict[str, Any] = {
                "archive_kind": "ios_manifest_zip",
                "manifest_member": man_db_member,
                "archive_prefix": man_db_prefix,
                "entry_count": len(all_files),
                "sqlite_count": len(present_dbs),
            }
            summary_member = f"{man_db_prefix}summary.json"
            if summary_member in file_set:
                try:
                    summary = json.loads(zf.read(summary_member).decode("utf-8"))
                    if isinstance(summary, dict):
                        rng = summary.get("range")
                        if isinstance(rng, list) and len(rng) == 2:
                            result_meta["covered_from"] = str(rng[0])
                            result_meta["covered_until"] = str(rng[1])
                        if isinstance(summary.get("rows"), int):
                            result_meta["message_rows"] = summary["rows"]
                except Exception:
                    pass
            return result_meta

        member, prefix = find_zip_member(zf, JSON_MANIFESTS)
        if member is None:
            preview = [PurePosixPath(n).name for n in all_files[:8]]
            raise IngestionError(
                "WeChat archive must contain messages.json, messages.jsonl, ios_wechat_manifest.json, or Manifest.db",
                sample={"entry_count": len(all_files), "sample_filenames": preview},
            )

        raw_bytes = zf.read(member)
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise IngestionError(
                f"{member} is not valid UTF-8",
                sample={"member": PurePosixPath(member).name, "encoding_error": True},
            ) from exc

        records: list[Any] = []
        try:
            if member.endswith(".jsonl"):
                for line in text.splitlines():
                    if line.strip():
                        records.append(json.loads(line))
                        if len(records) >= 5:
                            break
            else:
                parsed = json.loads(text)
                if isinstance(parsed, dict) and isinstance(parsed.get("messages"), list):
                    records = parsed["messages"][:5]
                elif isinstance(parsed, list):
                    records = parsed[:5]
                else:
                    raise IngestionError(
                        "messages.json must be a JSON list or an object with a 'messages' list",
                        sample={"top_level_type": type(parsed).__name__},
                    )
        except json.JSONDecodeError as exc:
            raise IngestionError(
                f"Invalid JSON in {PurePosixPath(member).name}: line {exc.lineno}",
                sample={"member": PurePosixPath(member).name, "line": exc.lineno},
            ) from exc

        for idx, rec in enumerate(records):
            if not isinstance(rec, dict):
                raise IngestionError(
                    f"Message entry #{idx} must be a JSON object",
                    sample={"entry_index": idx, "entry_type": type(rec).__name__},
                )
            has_id = bool(rec.get("id") or rec.get("msg_id"))
            has_time = bool(rec.get("time") or rec.get("timestamp"))
            if not (has_id and has_time):
                raise IngestionError(
                    "Message entry is missing required 'id' (or 'msg_id') and 'time' (or 'timestamp') fields",
                    sample={"entry_index": idx, "present_keys": sorted(str(k) for k in rec.keys())[:12]},
                )

        return {
            "archive_kind": "json_export",
            "manifest_member": member,
            "archive_prefix": prefix,
            "entry_count": len(all_files),
        }


class WechatToL0(SourceExtension):
    """Multi-mode state machine for WeChat history archives and desktop live sync -> L0."""

    name = "wechat -> L0"
    input = "source:wechat"
    output = "L0:wechat"
    version = "0.3.0"
    title = "WeChat"
    description = "Chat history archives and ongoing desktop incremental sync."
    icon = "wechat"
    group = "Message"
    initial_state = "await_iphone_backup"

    steps = (
        StepSpec("await_iphone_backup", "iPhone backup"),
        StepSpec("await_zip_export", "Export archive", ("exporting",)),
        StepSpec("await_import", "Import archive", states=("await_import", "storing", "done")),
        StepSpec("await_db_key", "Database key", states=("await_desktop_login", "checking_client", "await_db_key")),
        StepSpec("await_sync", "Live sync", states=("await_sync", "syncing", "saving_sync", "live_done")),
    )

    def connections_for(self, state, data):
        history = (
            self.steps[0],
            self.steps[1],
            StepSpec("await_import", "Save history (L0)", ("storing", "done")),
        )
        if state not in ("await_iphone_backup", "await_zip_export", "exporting") and not data.get("backup_path"):
            history = history[2:]  # An existing archive bypasses backup and export.
        live = (
            StepSpec("await_desktop_login", "Desktop sign-in", ("checking_client",)),
            StepSpec("await_db_key", "Database key"),
            StepSpec("await_sync", "Sync messages", ("syncing",)),
            StepSpec("saving_sync", "Save changes (L0)", ("live_done",)),
        )
        package = data.get("sync_package") or (state == "await_sync" and data.get("sync_path"))
        if package and state in ("await_sync", "syncing", "saving_sync", "live_done"):
            live = (StepSpec("await_sync", "Check sync package", ("syncing",)), live[-1])
        elif data.get("encrypted") is False and state != "await_db_key":
            live = (live[0], *live[2:])
        next_step = {
            "await_iphone_backup": "Choose an iPhone backup or an existing WeChat archive.",
            "await_zip_export": "Export your WeChat history from the iPhone backup.",
            "await_import": "Import the exported archive to make your messages searchable.",
            "await_desktop_login": "Sign in to WeChat on your Mac to set up live sync.",
            "await_db_key": "Verify the database key locally to sync new messages from WeChat for Mac.",
            "await_sync": "Import the sync package." if package else "Sync new messages from WeChat for Mac.",
        }.get(state, "")
        return (
            ConnectionSpec("iOS", history, "Import chats (L1)",
                           ("ios_backup", "ios_manifest_zip", "json_export"), next_step),
            ConnectionSpec("macOS", live, "Merge messages (L1)", ("json_sync",), next_step),
        )

    def new_pipeline(self, params: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        init_data: dict[str, Any] = {}
        label = params.get("label") or params.get("pipeline_title")
        if isinstance(label, str) and label.strip():
            init_data["pipeline_title"] = label.strip()
        mode = str(params.get("mode") or "").strip().lower()
        if mode == "live":
            return "await_desktop_login", init_data
        return "await_iphone_backup", init_data

    def describe_state(self, state: str, data: Mapping[str, Any], ctx: SourceContext) -> StateView:
        has_key = bool(ctx.credentials.get("db_key"))
        match state:
            case "await_iphone_backup":
                return StateView(
                    category="waiting",
                    progress="1/5",
                    hint=(
                        "Guide the user to connect iPhone to Mac and run an unencrypted local backup in Finder "
                        "(or pass backup_dir pointing to a backup folder on external SSD), then call check_backup. "
                        "If an exported WeChat zip is already available, call skip_to_import / import_zip; "
                        "to skip history archive and set up Desktop WeChat live sync directly, call check_client."
                    ),
                    actions=[
                        ActionSpec(
                            name="check_backup",
                            description="Inspect macOS iPhone backup directory for unencrypted WeChat data",
                            params={"backup_dir": "Optional path to MobileSync/Backup or specific device folder"},
                        ),
                        ActionSpec(
                            name="skip_to_import",
                            description="Jump directly to step 3 when a WeChat archive zip is already exported",
                            params={"zip_path": "Optional local path to exported WeChat zip"},
                        ),
                        ActionSpec(
                            name="import_zip",
                            description="Directly validate and import an already-exported WeChat zip archive",
                            params={"zip_path": "Local path to exported WeChat zip"},
                        ),
                        ActionSpec(
                            name="check_client",
                            description="Skip iPhone archive and inspect local Desktop WeChat xwechat_files for live sync",
                            params={"wechat_dir": "Optional path to xwechat_files or account directory"},
                        ),
                    ],
                )
            case "await_zip_export":
                return StateView(
                    category="waiting",
                    progress="2/5",
                    hint=(
                        f"Verified unencrypted iPhone backup ({data.get('device_name', 'iPhone')}, "
                        f"iOS {data.get('ios_version', '?')}, {data.get('backup_time', '?')}, "
                        f"{data.get('wechat_files', 0)} WeChat files, {data.get('message_dbs', 0)} message DBs "
                        f"at {data.get('backup_path')}). Call export_backup_zip to package WeChat databases directly "
                        "from this backup into L0, or export via an external tool and call skip_to_import / import_zip."
                    ),
                    actions=[
                        ActionSpec(
                            name="export_backup_zip",
                            description="Package WeChat SQLite databases (and optional media) from verified iPhone backup into L0 zip",
                            params={"include_media": "Optional 'true' or 'false' (default 'false')"},
                        ),
                        ActionSpec(
                            name="skip_to_import",
                            description="Advance to step 3 to import an externally exported WeChat zip",
                            params={"zip_path": "Optional local path to exported WeChat zip"},
                        ),
                        ActionSpec(
                            name="import_zip",
                            description="Validate and store an externally exported WeChat zip into L0",
                            params={"zip_path": "Local path to exported WeChat zip"},
                        ),
                        ActionSpec(
                            name="check_backup",
                            description="Re-scan iPhone backup directory after a newer backup",
                            params={"backup_dir": "Optional path to MobileSync/Backup or device folder"},
                        ),
                    ],
                )
            case "await_import":
                saved_zip = data.get("zip_path")
                zip_hint = f" (staged path: {saved_zip})" if saved_zip else ""
                return StateView(
                    category="waiting",
                    progress="3/5",
                    hint=(
                        f"Ready to import exported WeChat archive{zip_hint}. "
                        "Call import_zip with zip_path to validate, store into L0, and normalize into L1 and search."
                    ),
                    actions=[
                        ActionSpec(
                            name="import_zip",
                            description="Validate and import the exported WeChat zip archive into L0 and L1",
                            params={"zip_path": "Local path to exported WeChat zip (optional if already set)"},
                        ),
                        ActionSpec(
                            name="check_backup",
                            description="Switch to inspecting a local macOS iPhone backup directory",
                            params={"backup_dir": "Optional path to MobileSync/Backup or device folder"},
                        ),
                    ],
                )
            case "exporting":
                return StateView("running", "2/5", "Exporting the iPhone backup.", [])
            case "storing":
                return StateView(
                    category="running",
                    progress="3/5",
                    hint="Packaging, validating, and storing WeChat archive into L0...",
                    actions=[],
                )
            case "done":
                return StateView(
                    category="idle",
                    progress="3/5",
                    hint=(
                        f"WeChat history archive imported into L0 ({data.get('last_l0_ref', 'ok')}). "
                        "Call check_client (or import_sync) to continue into Desktop WeChat incremental live sync."
                    ),
                    actions=[
                        ActionSpec(
                            name="check_client",
                            description="Continue into step 4 to set up Desktop WeChat incremental live sync",
                            params={"wechat_dir": "Optional path to xwechat_files or account directory"},
                        ),
                        ActionSpec(
                            name="import_sync",
                            description="Directly append an incremental WeChat Live sync package (.jsonl, .json, or .zip)",
                            params={"sync_path": "Local path to incremental sync file"},
                        ),
                        ActionSpec(
                            name="skip_to_import",
                            description="Re-open step 3 for another exported WeChat zip",
                            params={"zip_path": "Optional local path to exported WeChat zip"},
                        ),
                        ActionSpec(
                            name="import_zip",
                            description="Import an additional WeChat export zip directly",
                            params={"zip_path": "Local path to exported WeChat zip"},
                        ),
                        ActionSpec(
                            name="start_new_import",
                            description="Reset this pipeline to step 1",
                            params={},
                        ),
                    ],
                )
            case "checking_client":
                return StateView("running", "4/5", "Checking desktop WeChat.", [])
            case "await_desktop_login":
                return StateView(
                    category="waiting",
                    progress="4/5",
                    hint=(
                        "Ensure macOS Desktop WeChat is logged in locally, then call check_client "
                        "to inspect xwechat_files databases; or call skip_to_sync / import_sync directly "
                        "with an incremental sync package."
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
                        "Store the local SQLCipher key(s) out-of-band via 'beaverlife auth set wechat db_key', "
                        "then call verify_key; or call import_sync with a pre-decrypted incremental package."
                    )
                )
                return StateView(
                    category="waiting",
                    progress="4/5",
                    hint=(
                        f"Detected desktop WeChat databases ({data.get('message_dbs', 0)} encrypted shards, "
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
                    progress="5/5",
                    hint=(
                        f"Ready for incremental WeChat Live sync{staged_note}. "
                        "Call sync_desktop to decrypt local xwechat_files with db_key, or import_sync with sync_path."
                    ),
                    actions=[
                        ActionSpec(
                            name="sync_desktop",
                            description="Decrypt local Desktop WeChat databases + WAL using db_key and append to L0",
                            params={
                                "wechat_dir": "Optional path to xwechat_files or account directory",
                                "since_ts": "Optional Unix timestamp watermark (default 0)",
                            },
                        ),
                        ActionSpec(
                            name="import_sync",
                            description="Validate and store an incremental sync package (.jsonl, .json, or .zip) into L0",
                            params={"sync_path": "Local path to incremental .jsonl/.json/.zip"},
                        ),
                        ActionSpec(
                            name="check_client",
                            description="Re-check local Desktop WeChat client status",
                            params={"wechat_dir": "Optional path to xwechat_files or account directory"},
                        ),
                    ],
                )
            case "syncing" | "saving_sync":
                return StateView(
                    category="running",
                    progress="5/5",
                    hint="Appending incremental WeChat Live package into L0 and updating L1...",
                    actions=[],
                )
            case "live_done":
                until = data.get("covered_until")
                watermark = f", covered until {until}" if until else ""
                return StateView(
                    category="idle",
                    progress="5/5",
                    hint=f"WeChat Live synced ({data.get('last_l0_ref', 'ok')}{watermark}).",
                    actions=[
                        ActionSpec(
                            name="sync_desktop",
                            description="Run another incremental decrypt & sync from local Desktop WeChat",
                            params={
                                "wechat_dir": "Optional path to xwechat_files or account directory",
                                "since_ts": "Optional Unix timestamp watermark",
                            },
                        ),
                        ActionSpec(
                            name="import_sync",
                            description="Append another incremental WeChat Live sync package",
                            params={"sync_path": "Local path to incremental .jsonl/.json/.zip"},
                        ),
                        ActionSpec(
                            name="skip_to_sync",
                            description="Return to step 3 for the next incremental sync",
                            params={"sync_path": "Optional local path to incremental sync file"},
                        ),
                    ],
                )
            case _:
                raise IngestionError(f"Unknown WeChat ingestion state: {state!r}")

    def act(self, ctx: SourceContext, state: str, action: str, params: Mapping[str, Any]) -> str:
        from beaverlife.extensions.wechat.live import (
            export_desktop_wechat_incremental_json,
            inspect_desktop_wechat_client,
            parse_stored_db_keys,
            validate_live_sync_package,
        )

        match (state, action):
            case ("await_iphone_backup" | "await_zip_export" | "await_import", "check_backup"):
                info = inspect_ios_wechat_backup(params.get("backup_dir"))
                ctx.data.update(
                    mode="history",
                    backup_path=info.backup_path,
                    device_name=info.device_name,
                    ios_version=info.ios_version,
                    backup_time=info.backup_time,
                    wechat_files=info.wechat_files,
                    message_dbs=info.message_dbs,
                )
                return "await_zip_export"

            case ("await_iphone_backup" | "await_zip_export" | "done", "skip_to_import"):
                ctx.data["mode"] = "history"
                maybe_zip = params.get("zip_path")
                if isinstance(maybe_zip, str) and maybe_zip.strip():
                    ctx.data["zip_path"] = str(Path(maybe_zip).expanduser().resolve())
                return "await_import"

            case ("await_zip_export", "export_backup_zip"):
                backup_path = ctx.data.get("backup_path")
                if not backup_path:
                    raise IngestionError("No verified backup_path in state; run check_backup first")
                raw_media_flag = str(params.get("include_media", "false")).strip().lower()
                include_media = raw_media_flag in {"1", "true", "yes"}
                ctx.transition("exporting")
                staged_zip = ctx.staging_dir / f"wechat_ios_{int(time.time())}.zip"
                try:
                    export_ios_wechat_backup_to_zip(backup_path, staged_zip, include_media=include_media)
                    meta = validate_wechat_zip(staged_zip)
                    ctx.transition("storing")
                    l0 = ctx.put_l0_file(staged_zip, mime_type="application/zip", metadata=meta)
                finally:
                    if staged_zip.exists():
                        staged_zip.unlink()
                ctx.data["last_l0_ref"] = l0.ref
                ctx.data["last_entry_count"] = meta["entry_count"]
                return "done"

            case ("await_iphone_backup" | "await_zip_export" | "await_import" | "done", "import_zip"):
                zip_path = params.get("zip_path") or ctx.data.get("zip_path")
                if not zip_path or not isinstance(zip_path, str):
                    raise IngestionError(
                        "import_zip requires a non-empty 'zip_path' parameter",
                        sample={"missing_param": "zip_path"},
                    )
                ctx.transition("storing")
                meta = validate_wechat_zip(zip_path)
                l0 = ctx.put_l0_file(zip_path, mime_type="application/zip", metadata=meta)
                ctx.data["last_l0_ref"] = l0.ref
                ctx.data["last_entry_count"] = meta["entry_count"]
                ctx.data.pop("zip_path", None)
                return "done"

            case ("done", "start_new_import"):
                return "await_iphone_backup"

            case (
                "await_iphone_backup"
                | "await_zip_export"
                | "await_import"
                | "done"
                | "await_desktop_login"
                | "await_db_key"
                | "await_sync"
                | "live_done",
                "check_client",
            ):
                ctx.transition("checking_client")
                cinfo = inspect_desktop_wechat_client(params.get("wechat_dir"))
                ctx.data.pop("sync_package", None)
                ctx.data.update(
                    wechat_root=cinfo.wechat_root,
                    message_dbs=cinfo.message_dbs,
                    encrypted=cinfo.encrypted,
                    latest_mtime=cinfo.latest_mtime,
                    process_running=cinfo.process_running,
                )
                if not cinfo.encrypted or bool(ctx.credentials.get("db_key")):
                    return "await_sync"
                return "await_db_key"

            case ("await_db_key", "verify_key"):
                keys = parse_stored_db_keys(ctx.credentials.get("db_key") or "")
                ctx.data["key_verified"] = True
                ctx.data["key_count"] = len(keys)
                return "await_sync"

            case (
                "await_iphone_backup"
                | "done"
                | "await_desktop_login"
                | "await_db_key"
                | "live_done",
                "skip_to_sync",
            ):
                ctx.data["sync_package"] = True
                maybe_sync = params.get("sync_path")
                if isinstance(maybe_sync, str) and maybe_sync.strip():
                    ctx.data["sync_path"] = str(Path(maybe_sync).expanduser().resolve())
                return "await_sync"

            case ("await_sync" | "live_done", "sync_desktop"):
                ctx.data.pop("sync_package", None)
                ctx.transition("checking_client")
                wechat_dir = params.get("wechat_dir") or ctx.data.get("wechat_root")
                cinfo = inspect_desktop_wechat_client(str(wechat_dir) if wechat_dir else None)
                keys = parse_stored_db_keys(ctx.credentials.get("db_key") or "") if cinfo.encrypted else []
                since_raw = params.get("since_ts")
                since_ts = int(since_raw) if (since_raw is not None and str(since_raw).isdigit()) else int(ctx.data.get("since_ts") or 0)
                ctx.transition("syncing")
                staged_json = ctx.staging_dir / f"wechat_live_{int(time.time())}.json"
                try:
                    export_desktop_wechat_incremental_json(
                        str(wechat_dir) if wechat_dir else None,
                        keys,
                        staged_json,
                        since_ts=since_ts,
                    )
                    meta = validate_live_sync_package(staged_json)
                    ctx.transition("saving_sync")
                    l0 = ctx.put_l0_file(staged_json, mime_type="application/json", metadata=meta)
                finally:
                    if staged_json.exists():
                        staged_json.unlink()
                ctx.data["last_l0_ref"] = l0.ref
                ctx.data["last_entry_count"] = meta.get("entry_count", 0)
                if meta.get("covered_until"):
                    ctx.data["covered_until"] = meta["covered_until"]
                return "live_done"

            case (
                "await_iphone_backup"
                | "done"
                | "await_desktop_login"
                | "await_db_key"
                | "await_sync"
                | "live_done",
                "import_sync",
            ):
                ctx.data["sync_package"] = True
                ctx.transition("syncing")
                sync_path = params.get("sync_path") or ctx.data.get("sync_path")
                if not sync_path or not isinstance(sync_path, str):
                    raise IngestionError(
                        "import_sync requires a non-empty 'sync_path' parameter",
                        sample={"missing_param": "sync_path"},
                    )
                meta = validate_live_sync_package(sync_path)
                ctx.transition("saving_sync")
                mime = "application/zip" if meta.get("sync_format") == "zip" else "application/json"
                l0 = ctx.put_l0_file(sync_path, mime_type=mime, metadata=meta)
                ctx.data["last_l0_ref"] = l0.ref
                ctx.data["last_entry_count"] = meta.get("entry_count", 0)
                if meta.get("covered_until"):
                    ctx.data["covered_until"] = meta["covered_until"]
                ctx.data.pop("sync_path", None)
                return "live_done"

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
            raise IngestionError(f"L0 archive blob missing on disk for {record.ref}")
        if inner_path is None:
            return blob_path.read_bytes(), record.mime_type or "application/zip"

        norm = PurePosixPath(inner_path.lstrip("/"))
        if ".." in norm.parts:
            raise IngestionError("Path traversal in archive inner_path is forbidden")
        rel = norm.as_posix()

        with zipfile.ZipFile(blob_path, "r") as zf:
            names = set(zf.namelist())
            chosen: str | None = None
            prefix = str(record.metadata.get("archive_prefix") or "")
            if rel in names:
                chosen = rel
            elif prefix and f"{prefix}{rel}" in names:
                chosen = f"{prefix}{rel}"
            else:
                _, detected_prefix = find_zip_member(zf, ALL_MANIFESTS)
                if detected_prefix and f"{detected_prefix}{rel}" in names:
                    chosen = f"{detected_prefix}{rel}"
                    prefix = detected_prefix

            if chosen is None and record.metadata.get("archive_kind") == "ios_manifest_zip":
                man_member = str(record.metadata.get("manifest_member") or f"{prefix}{IOS_BACKUP_MANIFEST_DB}")
                if man_member in names:
                    with tempfile.TemporaryDirectory() as tmp_dir:
                        man_path = Path(tmp_dir) / "Manifest.db"
                        with zf.open(man_member) as src_f, man_path.open("wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)
                        conn = sqlite3.connect(f"file:{quote(str(man_path))}?mode=ro", uri=True)
                        try:
                            row = conn.execute(
                                "SELECT fileID FROM Files WHERE domain = 'AppDomain-com.tencent.xin' AND relativePath = ? LIMIT 1",
                                (rel,),
                            ).fetchone()
                        finally:
                            conn.close()
                    if row and isinstance(row[0], str) and len(row[0]) >= 3:
                        fid = row[0]
                        cand = f"{prefix}{fid[:2]}/{fid}"
                        if cand in names:
                            chosen = cand

            if chosen is None:
                raise IngestionError(
                    f"Attachment {rel!r} not found inside {record.ref}",
                    sample={"requested_inner_path": PurePosixPath(rel).name},
                )
            data = zf.read(chosen)
            mime = mimetypes.guess_type(rel)[0] or mimetypes.guess_type(chosen)[0] or "application/octet-stream"
            return data, mime
