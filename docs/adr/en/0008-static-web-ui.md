# ADR-0008: Static Web UI

2026-12-25

## Context

Life Tracker is a local dashboard for browsing statistics and guiding imports. Rendering the same cards in Python on first load and JavaScript on refresh creates two implementations that can disagree. Filters and charts need browser state, but they do not justify a separate frontend service or build toolchain.

## Decision

**Separate the code, ship one application.** `beaverlife ui` serves the frontend and backend from the same origin. The Python package includes the static assets and works offline without Node.js, a bundler, or a CDN.

| Boundary | Responsibility |
|---|---|
| Python standard-library HTTP server | Serve packaged assets, read-only JSON under `/api/`, and agent guides under `/welcome/`. Return exact counts and structured data, not HTML fragments or formatted labels. |
| Browser | Use semantic HTML, native CSS and JavaScript ES modules in `beaverlife/static/`. Own layout, navigation, filters, formatting and rendering. Use the same rendering code on first load and refresh. |

For example, the backend returns daily counts by record type. The browser selects the year and type and draws the heatmap with CSS Grid. It never downloads individual messages to compute the chart. The UI hands off ingestion to the agent via [ADR-0004](0004-agentic-ingestion-state-machine.md).

## Visual style

- Use a quiet, neutral palette, system fonts, fine borders and consistent spacing. Follow the system light or dark theme. Reserve color for data, status and source identity.
- Use shared CSS variables, native controls and local SVGs. Pair simple outline icons in the sidebar with recognizable icons for each source. Borrow the neutral, compact style of [KOReader Sync Board](https://github.com/varrcan/koreader-sync-board), not its layout or React stack.
- Give data priority over decoration. Use compact counts such as `908.7k` and `1.2m`, with exact values on hover.
- Keep the selected tab and filters stable across refreshes. Do not flash another tab, clear the last good data during polling, or show a failed request as zero.

## Consequences

The browser must handle loading, empty and error states explicitly. Verify these states, keyboard interaction, narrow screens and both themes in a real browser. Reconsider a framework only if shared state or repeated component logic becomes a demonstrated maintenance problem.
