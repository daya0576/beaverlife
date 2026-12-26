# beaverlife

Personal data as context for AI agents.

<p>
  <a href="docs/screenshots/connections.png"><img src="docs/screenshots/connections.png" width="49%" alt="Connections: import progress for WeChat on macOS"></a>
  <a href="docs/screenshots/statistics.png"><img src="docs/screenshots/statistics.png" width="49%" alt="Statistics: daily activity and record counts by connection"></a>
  <a href="docs/screenshots/flow.png"><img src="docs/screenshots/flow.png" width="49%" alt="Data flow: from raw archives through normalized records to the search index"></a>
  <a href="docs/screenshots/home.png"><img src="docs/screenshots/home.png" width="49%" alt="Home: archive size and imported records by type"></a>
</p>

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
