# beaverlife

Personal data as context for AI agents. [Demo](https://beaverlife.pages.dev/demo/latest/#home)

[![Connections: import progress for WeChat on macOS](docs/screenshots/connections.png)](docs/screenshots/connections.png)

<details>
<summary>Statistics: activity by connection</summary>

[![Activity calendar and connection totals](docs/screenshots/statistics.png)](docs/screenshots/statistics.png)

</details>

<details>
<summary>Data flow: from archives to search</summary>

[![Sources, normalized records and the search index](docs/screenshots/flow.png)](docs/screenshots/flow.png)

</details>

<details>
<summary>Home: storage and record totals</summary>

[![Storage overview and record breakdown](docs/screenshots/home.png)](docs/screenshots/home.png)

</details>

## Quick Start

Send this link to your coding agent (Claude Code, Codex, Pi, or Cursor) on the machine where you keep your data:

https://raw.githubusercontent.com/daya0576/beaverlife/main/WELCOME.md

Your agent will guide you through installation and ask what to import and where to store it. Then ask a question like “When did we last discuss the quarterly report?”

## ADR

| ID | Title | Description |
|---|---|---|
| 0001 | [Primitives](docs/adr/en/0001-minimal-canonical-primitives.md) | All data converges into Message, Document, Media and Entity. |
| 0002 | [Data Layers](docs/adr/en/0002-layered-data-architecture.md) | Read from permanent archives or source references, normalize records, and build views. |
| 0003 | [Extensions](docs/adr/en/0003-microkernel-extension-architecture.md) | Every data flow is an extension stitched by input/output; nodes stay fixed. |
| 0004 | [Agentic Ingestion](docs/adr/en/0004-agentic-ingestion-state-machine.md) | Source extensions own persisted state machines; agents drive them through standard tools. |
| 0005 | [Agentic Consumption](docs/adr/en/0005-minimal-agentic-consumption-search.md) | Agents consume data only through views; v1 exposes search and get. |
| 0006 | [Core Boundary](docs/adr/en/0006-core-extension-boundary.md) | The core holds only what every extension needs. |
| 0007 | [Self-Evolution](docs/adr/en/0007-self-evolution-agent-issue.md) | Verified facts from ingestion or use file sanitized issues that trigger workflow and extension optimization. |
| 0008 | [Static Web UI](docs/adr/en/0008-static-web-ui.md) | A native browser frontend and Python JSON API ship together without a frontend build step. |
| 0009 | [Static Demo](docs/adr/en/0009-static-demo.md) | The public demo uses real counts, fictional records and no personal API. |
| 0010 | [L0 References and Incremental Sync](docs/adr/en/0010-l0-references-and-incremental-sync.md) | Search one index, with optional incremental sync before or after the query. |

## Build ADR Site

After editing any ADR, regenerate the static page:

```bash
python3 docs/site/build.py
```

## License

[MITNC-1.1](LICENSE): MIT with an exclusion for AI labs that restrict public research. Source-available, not OSI open source.
