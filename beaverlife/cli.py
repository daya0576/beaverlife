"""CLI for beaverlife: welcome bootstrap, init, minimal web UI, ingestion, consumption, and local auth."""

from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
import sys
from typing import Any
import webbrowser

from beaverlife.core.kernel import Kernel, init_home
from beaverlife.core.models import ValidationError
from beaverlife.extensions import register_builtin_extensions
from beaverlife.ui import build_snapshot, create_ui_server


def _parse_kv_params(pairs: list[str] | None, raw_json: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if raw_json:
        loaded = json.loads(raw_json)
        if not isinstance(loaded, dict):
            raise ValidationError("--params-json must decode to a JSON object")
        params.update(loaded)
    for item in pairs or []:
        if "=" not in item:
            raise ValidationError(f"Invalid --param {item!r}; expected KEY=VALUE")
        key, val = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValidationError(f"Empty key in --param {item!r}")
        params[key] = val
    return params


def _build_welcome_payload(home_override: Path | str | None = None) -> dict[str, Any]:
    snap = build_snapshot(home_override)
    return {
        "version": snap["version"],
        "initialized": snap["initialized"],
        "origin": snap["origin"],
        "home": snap["home"],
        "config_path": snap["config_path"],
        "totals": snap["totals"],
        "sources": snap["sources"],
        "pipelines": snap.get("pipelines", []),
        "commands": {
            "welcome": "beaverlife welcome [--json]",
            "init": "beaverlife init <data_dir>",
            "ui": "beaverlife ui [--host 127.0.0.1] [--port 7780] [--open]",
            "list": "beaverlife list",
            "pipelines": "beaverlife pipelines [--source <source>]",
            "start": "beaverlife start <source> [-p key=value]",
            "status": "beaverlife status <pipeline_id_or_source>",
            "act": "beaverlife act <pipeline_id_or_source> <action> [-p key=value]",
            "inspect": "beaverlife inspect <pipeline_id_or_source>",
            "auth": "beaverlife auth set <source> <key>",
            "search": 'beaverlife search "<query>" [--type Message|Document|Media|Entity] [--source <src>] [--live] [--entity <name>] [--since <iso>] [--until <iso>]',
            "get": 'beaverlife get "<id>" [--context 3] [--live] [--raw]',
        },
        "agent_rules": [
            "First Run & Ingestion: if `initialized` is false, inspect free disk space / external SSDs, ask the user to choose `<data_dir>`, and run `beaverlife init <data_dir>` first. Then inspect `beaverlife status <source>`, follow `hint` to guide the user in natural language, never accept or pass passwords/API keys in chat (ask the user to run `beaverlife auth set <source> <key>` locally), and execute only actions listed in `actions`.",
            "Consumption: use `beaverlife search` for stable IDs and snippets, then `beaverlife get <id>` for full content, thread context, or materialized `blob_path`. "
            "For current local data, use search --live --source imessage, apple-mail, pi or immich (default: last 24 hours) and get --live.",
            "Self-Evolution (ADR-0007): on any failure, data defect, unknown format, slow query, missing capability, or user complaint (quote exact user words), do NOT modify code directly. Propose creating a GitHub issue; once the user agrees, deduplicate against existing issues and include Type, Symptom, sanitized Sample from `beaverlife inspect <source>`, and Scope (extension + version).",
        ],
    }


def _format_welcome_text(payload: dict[str, Any]) -> str:
    totals = payload["totals"]
    if payload["initialized"]:
        home_line = f"Home: {payload['home']}"
    else:
        home_line = f"Home: not initialized yet (run 'beaverlife init <data_dir>' before importing; default {payload['home']})"

    lines = [
        f"beaverlife v{payload['version']}",
        home_line,
        f"Data: {totals['l0_archives']} L0 archives, {totals['l0_references']} references, "
        f"{totals['l1_records']} L1 records",
        "",
        "Sources:",
    ]
    sources = payload["sources"]
    if not sources:
        lines.append("  (none registered)")
    else:
        for src in sources:
            tag = "uninitialized" if not payload["initialized"] else f"{src['category']} {src['progress']}"
            lines.append(
                f"  {src['source']:<12} [{tag}] "
                f"state={src['state']} ({src['l0_count']} L0, {src['l1_count']} L1)"
            )

    lines.extend(
        [
            "",
            "Commands:",
            "  beaverlife init <data_dir>                 Initialize storage directory and save config",
            "  beaverlife ui [--port 7780]                Launch minimal Web UI with copyable agent prompts",
            "  beaverlife status <source>                 Show current step, guidance hint, and allowed actions",
            "  beaverlife act <source> <action> -p k=v    Advance ingestion state machine (or resume / reset)",
            "  beaverlife inspect <source>                Show failure details and sanitized sample",
            "  beaverlife auth set <source> <key>         Store credentials locally (never pass secrets via agent)",
            '  beaverlife search "<query>" [filters]      Search personal context (returns stable IDs + snippets)',
            '  beaverlife search --live --source <source> Read recent messages directly without syncing',
            '  beaverlife get "<id>" [--context 3]        Read full record, thread context, or binary blob_path',
            "",
            "Agent Rules:",
        ]
    )
    for idx, rule in enumerate(payload["agent_rules"], start=1):
        lines.append(f"  {idx}. {rule}")
    return "\n".join(lines) + "\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="beaverlife",
        description="Personal data as context for AI agents.",
        epilog="Run 'beaverlife' or 'beaverlife welcome' for live status and agent operating rules.",
    )
    parser.add_argument(
        "--home",
        help="Override BEAVERLIFE_HOME data directory (default: $BEAVERLIFE_HOME, config.json, or ~/.beaverlife)",
    )
    sub = parser.add_subparsers(dest="command", required=False)

    p_welcome = sub.add_parser("welcome", help="Show live overview, quick commands, and agent operating rules")
    p_welcome.add_argument("--json", action="store_true", dest="as_json", help="Emit welcome payload as JSON")

    p_init = sub.add_parser("init", help="Initialize storage directory and persist ~/.config/beaverlife/config.json")
    p_init.add_argument("data_dir", help="Directory for L0 archives, L1 store, and derived views (external SSD recommended)")

    p_ui = sub.add_parser("ui", help="Start minimal Web UI listing ingestible datasources and copyable agent prompts")
    p_ui.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1; use 0.0.0.0 for LAN)")
    p_ui.add_argument("--port", type=int, default=7780, help="Bind port (default: 7780)")
    p_ui.add_argument("--open", action="store_true", dest="open_browser", help="Open Web UI in default browser")

    sub.add_parser("list", help="List registered ingestion data sources")

    p_pipes = sub.add_parser("pipelines", help="List independent ingestion pipeline runs")
    p_pipes.add_argument("--source", help="Optional source filter (e.g. wechat)")

    p_start = sub.add_parser("start", help="Start a new independent ingestion pipeline run")
    p_start.add_argument("source", help="Source name (e.g. wechat)")
    p_start.add_argument(
        "-p",
        "--param",
        action="append",
        help="Pipeline initialization parameter as KEY=VALUE (e.g. mode=history or mode=live)",
    )
    p_start.add_argument("--params-json", help="Pipeline initialization parameters as JSON")

    p_status = sub.add_parser("status", help="Show a pipeline run (or source) state and next actions")
    p_status.add_argument("source", help="Pipeline ID (e.g. wechat-1) or source name (e.g. wechat)")

    p_act = sub.add_parser("act", help="Execute an allowed action on a pipeline run (or source)")
    p_act.add_argument("source", help="Pipeline ID (e.g. wechat-1) or source name (e.g. wechat)")
    p_act.add_argument("action", help="Action name (or resume / retry_downstream / reset when failed)")
    p_act.add_argument(
        "-p",
        "--param",
        action="append",
        help="Action parameter as KEY=VALUE (repeatable)",
    )
    p_act.add_argument("--params-json", help="Action parameters as a JSON object")

    p_inspect = sub.add_parser("inspect", help="Show failure diagnostics and sanitized samples")
    p_inspect.add_argument("source", help="Pipeline ID (e.g. wechat-1) or source name (e.g. wechat)")

    p_recompute = sub.add_parser("recompute", help="Recompute transforms and views whose version changed")
    p_recompute.add_argument("--force", action="store_true", help="Force full rebuild of all L1 transforms and views")

    p_search = sub.add_parser("search", help="Search personal context via View:search")
    p_search.add_argument("query", nargs="?", default="", help="Search query text")
    p_search.add_argument("--type", choices=["Message", "Document", "Media", "Entity"], help="Filter by primitive type")
    p_search.add_argument("--source", help="Filter by source name")
    p_search.add_argument("--live", action="store_true",
                          help="Read imessage, apple-mail, pi or immich references directly (default: last 24h)")
    p_search.add_argument("--entity", help="Filter by entity name, alias, or account")
    p_search.add_argument("--since", help="Filter items at or after ISO timestamp")
    p_search.add_argument("--until", help="Filter items at or before ISO timestamp")
    p_search.add_argument("--limit", type=int, default=20, help="Maximum results (1..200)")

    p_get = sub.add_parser("get", help="Fetch full normalized item, thread context, or binary asset by ID")
    p_get.add_argument("id", help="Stable primitive ID returned by search")
    p_get.add_argument("--context", type=int, default=3, help="Surrounding thread messages to include (default: 3)")
    p_get.add_argument("--live", action="store_true", help="Read the current item directly, even if stored")
    p_get.add_argument("--raw", action="store_true", help="Write raw binary asset bytes directly to stdout")

    p_auth = sub.add_parser("auth", help="Out-of-band local credential management (never pass secrets via agent)")
    auth_sub = p_auth.add_subparsers(dest="auth_command", required=True)

    p_auth_set = auth_sub.add_parser("set", help="Store a credential key interactively or from stdin")
    p_auth_set.add_argument("source", help="Source name (e.g. immich)")
    p_auth_set.add_argument("key", help="Credential key name (e.g. api_key)")
    p_auth_set.add_argument("--stdin", action="store_true", help="Read secret value from stdin")

    p_auth_list = auth_sub.add_parser("list", help="List configured credential key names for a source")
    p_auth_list.add_argument("source", help="Source name")

    p_auth_del = auth_sub.add_parser("delete", help="Delete a credential key for a source")
    p_auth_del.add_argument("source", help="Source name")
    p_auth_del.add_argument("key", help="Credential key name")

    return parser


def _print_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    command = args.command or "welcome"
    home_override = Path(args.home) if args.home else None

    try:
        if command == "welcome":
            payload = _build_welcome_payload(home_override)
            if getattr(args, "as_json", False):
                _print_json(payload)
            else:
                sys.stdout.write(_format_welcome_text(payload))
            return 0

        if command == "init":
            res = init_home(args.data_dir)
            _print_json(
                {
                    "initialized": True,
                    "home": str(res.home),
                    "config_path": str(res.config_path),
                }
            )
            return 0

        if command == "ui":
            server = create_ui_server(args.host, args.port, home=home_override)
            bound_host, bound_port = server.server_address[:2]
            display_host = "127.0.0.1" if bound_host in ("0.0.0.0", "::") else str(bound_host)
            if not str(bound_host).startswith("127.") and bound_host != "::1":
                sys.stderr.write(
                    "Warning: no authentication. Anyone who can reach this port can read personal L1 samples.\n"
                )
            url = f"http://{display_host}:{bound_port}"
            sys.stdout.write(f"beaverlife ui listening on {url}\n")
            sys.stdout.flush()
            if args.open_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            return 0

        kernel = Kernel(home=home_override, read_only=getattr(args, "live", False))
        try:
            register_builtin_extensions(kernel)

            if command == "list":
                _print_json({"home": str(kernel.home), "sources": kernel.list_sources()})
                return 0

            if command == "pipelines":
                _print_json(
                    {
                        "home": str(kernel.home),
                        "pipelines": kernel.list_pipelines(source=args.source),
                    }
                )
                return 0

            if command == "start":
                params = _parse_kv_params(args.param, args.params_json)
                _print_json(kernel.start_pipeline(args.source, params))
                return 0

            if command == "status":
                _print_json(kernel.status(args.source))
                return 0

            if command == "act":
                params = _parse_kv_params(args.param, args.params_json)
                result = kernel.act(args.source, args.action, params)
                _print_json(result)
                return 1 if result.get("category") == "failed" else 0

            if command == "inspect":
                _print_json(kernel.inspect(args.source))
                return 0

            if command == "recompute":
                _print_json(kernel.recompute(force=bool(args.force)))
                return 0

            if command == "search":
                results = kernel.call_tool(
                    "search",
                    query=args.query,
                    live=args.live,
                    type=args.type,
                    source=args.source,
                    entity=args.entity,
                    since=args.since,
                    until=args.until,
                    limit=args.limit,
                )
                _print_json({"count": len(results), "results": results})
                return 0

            if command == "get":
                if args.raw:
                    detail = kernel.call_tool(
                        "get",
                        id=args.id,
                        context_messages=0,
                        live=args.live,
                        include_binary=True,
                        cache_binary=False,
                    )
                    raw_bytes = detail.get("binary")
                    if not isinstance(raw_bytes, (bytes, bytearray)):
                        raise ValidationError(f"Item {args.id!r} does not carry a binary asset for --raw")
                    sys.stdout.buffer.write(raw_bytes)
                    sys.stdout.buffer.flush()
                    return 0

                detail = kernel.call_tool(
                    "get",
                    id=args.id,
                    context_messages=args.context,
                    live=args.live,
                    include_binary=False,
                    cache_binary=True,
                )
                _print_json(detail)
                return 0

            if command == "auth":
                if args.auth_command == "set":
                    if args.stdin or not sys.stdin.isatty():
                        secret = sys.stdin.read().rstrip("\r\n")
                    else:
                        secret = getpass.getpass(f"Enter secret for {args.source}.{args.key}: ")
                    if not secret:
                        raise ValidationError("Secret value cannot be empty")
                    kernel.credentials.set(args.source, args.key, secret)
                    _print_json({"source": args.source, "key": args.key, "stored": True})
                    return 0

                if args.auth_command == "list":
                    _print_json({"source": args.source, "keys": kernel.credentials.list_keys(args.source)})
                    return 0

                if args.auth_command == "delete":
                    removed = kernel.credentials.delete(args.source, args.key)
                    _print_json({"source": args.source, "key": args.key, "deleted": removed})
                    return 0

            raise ValidationError(f"Unhandled command: {command!r}")
        finally:
            kernel.close()

    except Exception as exc:
        err_payload = {"error": type(exc).__name__, "message": str(exc)}
        sys.stderr.write(json.dumps(err_payload, ensure_ascii=False) + "\n")
        return 1
