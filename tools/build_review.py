#!/usr/bin/env python3
"""Embed docs/adr/{zh,en}/*.md into review/index.html so the page works offline via file://.

Chinese and English are maintained as two separate file trees with identical file names.

Usage: python3 tools/build_review.py
"""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
ADR_DIR = ROOT / "docs" / "adr"
TEMPLATE = ROOT / "tools" / "review.template.html"
OUT = ROOT / "review" / "index.html"
PLACEHOLDER = "/*__DOCS__*/[]"


def main() -> None:
    names = ["README.md"] + sorted(p.name for p in (ADR_DIR / "zh").glob("[0-9][0-9][0-9][0-9]-*.md"))
    en_names = ["README.md"] + sorted(p.name for p in (ADR_DIR / "en").glob("[0-9][0-9][0-9][0-9]-*.md"))
    assert names == en_names, f"zh/en file sets differ: {set(names) ^ set(en_names)}"
    docs = []
    for name in names:
        doc = {"id": "overview" if name == "README.md" else "adr-" + name[:4], "file": name, "status": ""}
        for lang in ("zh", "en"):
            text = (ADR_DIR / lang / name).read_text("utf-8")
            title = re.search(r"^#\s+(.+)$", text, re.M).group(1).strip()
            doc[lang] = {"title": title, "body": text}
            m = re.search(r"\b(Draft|Proposed|Accepted|Rejected|Deprecated|Superseded)\b", text)
            if m and name != "README.md":
                doc["status"] = m.group(1)
        docs.append(doc)

    payload = json.dumps(docs, ensure_ascii=False, indent=1).replace("</", "<\\/")
    tpl = TEMPLATE.read_text("utf-8")
    assert PLACEHOLDER in tpl, "placeholder missing in template"
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(tpl.replace(PLACEHOLDER, payload), "utf-8")
    print(f"wrote {OUT.relative_to(ROOT)} with {len(docs)} docs")


if __name__ == "__main__":
    main()
