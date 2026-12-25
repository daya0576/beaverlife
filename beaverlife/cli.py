"""JSON CLI for beaverlife ingestion, consumption, and out-of-band credential entry."""

from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
import sys
from typing import Any

from beaverlife.core.kernel import Kernel
from beaverlife.core.models import ValidationError
from beaverlife.extensions import register_builtin_extensions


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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="beaverlife",
        description="Personal data as context for AI agents.",
    )
    parser.add_argument(
        "--home",
        help="Override BEAVERLIFE_HOME data directory (default: $BEAVERLIFE_HOME or ~/.beaverlife)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List ingestion sources and their current states")

    p_status = sub.add_parser("status", help="Show an ingestion source's state and next actions")
    p_status.add_argument("source", help="Source name (e.g. wechat)")

    p_act = sub.add_parser("act", help="Execute an allowed action on an ingestion source")
    p_act.add_argument("source", help="Source name (e.g. wechat)")
    p_act.add_argument("action", help="Action name (or resume / retry_downstream / reset when failed)")
    p_act.add_argument(
        "-p",
        "--param",
        action="append",
        help="Action parameter as KEY=VALUE (repeatable)",
    )
    p_act.add_argument("--params-json", help="Action parameters as a JSON object")

    p_inspect = sub.add_parser("inspect", help="Show failure diagnostics and sanitized samples")
    p_inspect.add_argument("source", help="Source name (e.g. wechat)")

    p_recompute = sub.add_parser("recompute", help="Recompute transforms and views whose version changed")
    p_recompute.add_argument("--force", action="store_true", help="Force full rebuild of all L1 transforms and views")

    p_search = sub.add_parser("search", help="Search personal context via View:search")
    p_search.add_argument("query", nargs="?", default="", help="Search query text")
    p_search.add_argument("--type", choices=["Message", "Document", "Media", "Entity"], help="Filter by primitive type")
    p_search.add_argument("--source", help="Filter by source name")
    p_search.add_argument("--entity", help="Filter by entity name, alias, or account")
    p_search.add_argument("--since", help="Filter items at or after ISO timestamp")
    p_search.add_argument("--until", help="Filter items at or before ISO timestamp")
    p_search.add_argument("--limit", type=int, default=20, help="Maximum results (1..200)")

    p_get = sub.add_parser("get", help="Fetch full normalized item, thread context, or binary asset by ID")
    p_get.add_argument("id", help="Stable primitive ID returned by search")
    p_get.add_argument("--context", type=int, default=3, help="Surrounding thread messages to include (default: 3)")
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

    kernel = Kernel(home=Path(args.home) if args.home else None)
    try:
        register_builtin_extensions(kernel)

        if args.command == "list":
            _print_json({"home": str(kernel.home), "sources": kernel.list_sources()})
            return 0

        if args.command == "status":
            _print_json(kernel.status(args.source))
            return 0

        if args.command == "act":
            params = _parse_kv_params(args.param, args.params_json)
            result = kernel.act(args.source, args.action, params)
            _print_json(result)
            return 1 if result.get("category") == "failed" else 0

        if args.command == "inspect":
            _print_json(kernel.inspect(args.source))
            return 0

        if args.command == "recompute":
            _print_json(kernel.recompute(force=bool(args.force)))
            return 0

        if args.command == "search":
            results = kernel.call_tool(
                "search",
                query=args.query,
                type=args.type,
                source=args.source,
                entity=args.entity,
                since=args.since,
                until=args.until,
                limit=args.limit,
            )
            _print_json({"count": len(results), "results": results})
            return 0

        if args.command == "get":
            if args.raw:
                detail = kernel.call_tool(
                    "get",
                    id=args.id,
                    context_messages=0,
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
                include_binary=False,
                cache_binary=True,
            )
            _print_json(detail)
            return 0

        if args.command == "auth":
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

        raise ValidationError(f"Unhandled command: {args.command!r}")

    except Exception as exc:
        err_payload = {"error": type(exc).__name__, "message": str(exc)}
        sys.stderr.write(json.dumps(err_payload, ensure_ascii=False) + "\n")
        return 1
    finally:
        kernel.close()
