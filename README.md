# beaverlife

Personal data as context for AI agents.

## ADR

| ID | Title | Description |
|---|---|---|
| 0001 | [Primitives](docs/adr/en/0001-minimal-canonical-primitives.md) | All data converges into Message, Document, Media and Entity. |
| 0002 | [Data Layers](docs/adr/en/0002-layered-data-architecture.md) | Raw data is kept forever; normalized data and views can be rebuilt. |
| 0003 | [Extensions](docs/adr/en/0003-microkernel-extension-architecture.md) | Every data flow is an extension; the data model stays fixed. |
| 0004 | [Agentic Ingestion](docs/adr/en/0004-agentic-ingestion-state-machine.md) | Extensions own their state machines; agents drive them through standard tools. |
| 0005 | [Agentic Consumption](docs/adr/en/0005-minimal-agentic-consumption-search.md) | Agents use data only through views; v1 exposes search. |
| 0006 | [Core Boundary](docs/adr/en/0006-core-extension-boundary.md) | The core holds only what every extension needs. |
| 0007 | [Self-Evolution](docs/adr/en/0007-self-evolution-agent-issue.md) | Agents suggest an issue for any problem or user complaint. |

## Build

After editing any ADR, regenerate the page:

```
python3 docs/site/build.py
```

## License

[MITNC-1.1](LICENSE): MIT with an exclusion for AI labs that restrict public research. Source-available, not OSI open source.
