#!/usr/bin/env python3
"""Embed docs/adr/{zh,en}/*.md into docs/site/index.html so the page works offline via file://.

Chinese and English are maintained as two separate file trees with identical file names.
When a previous version is available (via --base or git history), changed ADRs also embed
their previous markdown body so the static page can highlight diffs offline.

Usage:
  python3 docs/site/build.py
  python3 docs/site/build.py --base HEAD
  python3 docs/site/build.py --base /path/to/previous/adr/dir
"""
import argparse
import json
import pathlib
import re
import subprocess

SITE = pathlib.Path(__file__).resolve().parent
ROOT = SITE.parent.parent
ADR_DIR = SITE.parent / "adr"
TEMPLATE = SITE / "template.html"
OUT = SITE / "index.html"
PLACEHOLDER = "/*__DOCS__*/[]"


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def detect_default_base() -> str | None:
    status = _git("status", "--porcelain", "--", "docs/adr")
    if status.returncode != 0:
        return None
    if status.stdout.strip():
        head = _git("rev-parse", "--verify", "--quiet", "HEAD")
        return "HEAD" if head.returncode == 0 else None
    last = _git("log", "-n", "1", "--format=%H", "--", "docs/adr")
    commit = last.stdout.strip()
    if last.returncode != 0 or not commit:
        return None
    parent = f"{commit}~1"
    return parent if _git("rev-parse", "--verify", "--quiet", parent).returncode == 0 else None


def read_prev_text(base: str | None, lang: str, name: str) -> str | None:
    if not base:
        return None
    base_path = pathlib.Path(base)
    if base_path.is_dir():
        candidate = base_path / lang / name
        return candidate.read_text("utf-8") if candidate.is_file() else ""
    rel = f"docs/adr/{lang}/{name}"
    shown = _git("show", f"{base}:{rel}")
    return shown.stdout if shown.returncode == 0 else ""


def main() -> None:
    parser = argparse.ArgumentParser(description="Build static ADR viewer HTML.")
    parser.add_argument("--diff", action="store_true", help="Embed previous versions for offline diff view.")
    parser.add_argument("--base", help="Git revision or ADR directory snapshot for diff comparison (implies --diff).")
    parser.add_argument("--no-diff", action="store_true", help="Omit previous versions from output (default).")
    args = parser.parse_args()

    if args.no_diff:
        base = None
    elif args.base:
        base = args.base
    elif args.diff:
        base = detect_default_base()
    else:
        base = None

    names = ["README.md"] + sorted(p.name for p in (ADR_DIR / "zh").glob("[0-9][0-9][0-9][0-9]-*.md"))
    en_names = ["README.md"] + sorted(p.name for p in (ADR_DIR / "en").glob("[0-9][0-9][0-9][0-9]-*.md"))
    assert names == en_names, f"zh/en file sets differ: {set(names) ^ set(en_names)}"
    docs = []
    changed_count = 0
    for name in names:
        doc: dict[str, object] = {"id": "overview" if name == "README.md" else "adr-" + name[:4], "file": name}
        doc_changed = False
        for lang in ("zh", "en"):
            text = (ADR_DIR / lang / name).read_text("utf-8")
            m = re.search(r"^#\s+(.+)$", text, re.M)
            assert m is not None, f"missing H1 in {lang}/{name}"
            entry: dict[str, str] = {"title": m.group(1).strip(), "body": text}
            prev = read_prev_text(base, lang, name)
            if prev is not None and prev != text:
                entry["prev"] = prev
                doc_changed = True
            doc[lang] = entry
        if doc_changed:
            changed_count += 1
        docs.append(doc)

    payload = json.dumps(docs, ensure_ascii=False, indent=1).replace("</", "<\\/")
    tpl = TEMPLATE.read_text("utf-8")
    assert PLACEHOLDER in tpl, "placeholder missing in template"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(tpl.replace(PLACEHOLDER, payload), "utf-8")
    suffix = f" ({changed_count} with diff vs {base})" if base else ""
    print(f"wrote {OUT.relative_to(ROOT)} with {len(docs)} docs{suffix}")


if __name__ == "__main__":
    main()
