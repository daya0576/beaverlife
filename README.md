# beaverlife

Personal data as context for AI agents.

**[Try the live demo](https://raw.githack.com/daya0576/beaverlife/gh-pages/index.html)** · Read-only snapshot with real counts and fictional records.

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

## ADR

| ID | Title | Description |
|---|---|---|
| 0001 | [Primitives](docs/adr/en/0001-minimal-canonical-primitives.md) | All data converges into Message, Document, Media and Entity. |
| 0002 | [Data Layers](docs/adr/en/0002-layered-data-architecture.md) | Raw data is kept forever; normalized data and views can be rebuilt. |
| 0003 | [Extensions](docs/adr/en/0003-microkernel-extension-architecture.md) | Every data flow is an extension stitched by input/output; nodes stay fixed. |
| 0004 | [Agentic Ingestion](docs/adr/en/0004-agentic-ingestion-state-machine.md) | Source extensions own persisted state machines; agents drive them through standard tools. |
| 0005 | [Agentic Consumption](docs/adr/en/0005-minimal-agentic-consumption-search.md) | Agents consume data only through views; v1 exposes search and get. |
| 0006 | [Core Boundary](docs/adr/en/0006-core-extension-boundary.md) | The core holds only what every extension needs. |
| 0007 | [Self-Evolution](docs/adr/en/0007-self-evolution-agent-issue.md) | Agents suggest an issue for any problem or user complaint via injected context. |
| 0008 | [Static Web UI](docs/adr/en/0008-static-web-ui.md) | A native browser frontend and Python JSON API ship together without a frontend build step. |
| 0009 | [Static Demo](docs/adr/en/0009-static-demo.md) | The public demo uses real counts, fictional records and no personal API. |

## Quick Start

```bash
uv run beaverlife ui --open
# Or initialize storage and inspect via CLI:
uv run beaverlife init "/path/to/data"
uv run beaverlife welcome
uv run beaverlife status wechat
uv run beaverlife search "report"
```

## Build ADR Site

After editing any ADR, regenerate the static page:

```bash
python3 docs/site/build.py
```

## License

[MITNC-1.1](LICENSE): MIT with an exclusion for AI labs that restrict public research. Source-available, not OSI open source.
