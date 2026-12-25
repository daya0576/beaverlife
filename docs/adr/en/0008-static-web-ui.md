# ADR-0008: Static Web UI

2026-12-25

## Context

beaverlife is designed for agents first. Users should not have to learn an admin console before they can ask an agent to do something. Life Tracker therefore keeps the graphical interface as simple as possible.

Rendering the same cards in Python on first load and JavaScript on refresh creates two implementations that can disagree. Filters and charts do not justify a separate frontend service or build toolchain.

## Decision

**Show only what people need to see or do directly.** Users can review statistics and progress, choose a source and copy a prompt. The agent guides ingestion as described in [ADR-0004](0004-agentic-ingestion-state-machine.md). Do not duplicate that workflow with a wizard for each source.

**Separate the code, ship one application.** `beaverlife ui` serves the frontend and backend from the same origin. The Python package includes the static assets and works offline without Node.js, a bundler, or a CDN.

| Layer | Responsibility |
|---|---|
| Backend | Use the Python standard library to serve static assets, read-only JSON under `/api/`, and agent guides under `/welcome/`. Return exact counts and structured data without formatting them for display. |
| Frontend | Use semantic HTML, native CSS and JavaScript ES modules in `beaverlife/static/` for layout, navigation, filtering, formatting and rendering. Use the same rendering code on first load and refresh. |

For example, the backend returns daily counts by record type. The browser selects the year and type and draws the heatmap with CSS Grid. It never downloads individual messages to compute the chart.

## Inspection, not administration

The primary tasks are checking ingestion progress and inspecting data quality. The UI is read-only. It does not provide search, write actions, custom view widgets or automatic quality judgments.

- Show progress per pipeline. The calendar measures **event time**, not import time, by server-local date. Filter by year, primitive type and source. Exclude undated records and entities from the calendar.
- Select a date to inspect matching L1 records below the calendar. Select a primitive count to sample that type across all dates, including undated entities.
- Randomly sample at most **10 records total** across the selection, without replacement. Keep the sample stable during polling. Change it only on explicit selection, filter change or resampling. No pagination.
- Group rows by primitive in tables with type-specific columns. Show stored names and IDs as defined in [ADR-0001](0001-minimal-canonical-primitives.md). Expand a row to inspect its complete L1 record, without fetching L0 or offering a separate copy action.

Bind to loopback by default. Explicit LAN access is unauthenticated: warn at startup that anyone who can reach the port can read personal samples. Do not preload samples or persist them in browser storage.

## Visual style

- Use a quiet, neutral palette, system fonts, fine borders and consistent spacing. Follow the system light or dark theme. Reserve color for data, status and source identity.
- Use shared CSS variables, native controls and local SVGs. Pair simple outline icons in the sidebar with recognizable icons for each source. Borrow the neutral, compact style of [KOReader Sync Board](https://github.com/varrcan/koreader-sync-board), not its layout or React stack.
- Give data priority over decoration. Use compact counts such as `908.7k` and `1.2m`, with exact values on hover.
- Keep the selected tab and filters stable across refreshes. Do not flash another tab, clear the last good data during polling, or show a failed request as zero.

## Consequences

The browser must handle loading, empty and error states explicitly. Verify these states, keyboard interaction, narrow screens and both themes in a real browser. Reconsider a framework only if shared state or repeated component logic becomes a demonstrated maintenance problem.
