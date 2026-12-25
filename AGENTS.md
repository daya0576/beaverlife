# AGENTS.md

## Language

- One language per file. Never mix Chinese and English in the same file.
- English is the primary language. `README.md`, `AGENTS.md` and code are English only.
- Chinese lives only in `docs/adr/zh/`, mirroring `docs/adr/en/` with identical file names.
- Exception: product names, code identifiers and fixed terms (e.g. `L0 Raw`, `Message`, `View`) may appear as-is in Chinese files.

## ADR

- Every ADR exists in both `docs/adr/en/` and `docs/adr/zh/`; update both in the same change.
- New ADRs take the next number. Never renumber existing ADRs.
- Keep ADRs short and table-first: Context, Decision, then tables. No implementation details.
- No decorative symbols: em dashes, middle dots, ellipses, curly quotes, arrows, emoji. Use `->` in code only.

## Build

After editing any ADR, run:

```
python3 docs/site/build.py
```

The build fails if `en/` and `zh/` do not contain the same files.
