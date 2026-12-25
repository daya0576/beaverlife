# AGENTS.md

## Do

- Keep this file to Do and Don't rules only.
- Treat a merged ADR as accepted.
- Maintain Beaverlife postmortems in this repository under `docs/postmortems/<language>/`, not as GitHub issues.
- For UI changes, take and inspect real browser screenshots yourself before delivery. Check the affected states on desktop and narrow screens in light and dark themes. Keep personal data out of screenshots.
- Format all UI counts consistently on first render and live updates: show counts below 1,000 exactly, otherwise use lowercase `k` or `m` with at most one decimal and no trailing `.0`. Show the exact count on hover. Keep file sizes, identifiers, versions, and step numbers in their native formats.

## Don't

- Don't mix Chinese and English in the same file.
- Don't add status fields to ADRs.
