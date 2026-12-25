# beaverlife

Personal data as context for AI agents.

## ADR

| ID | 中文 | English | Status |
|---|---|---|---|
| 0001 | [核心原语](docs/adr/zh/0001-minimal-canonical-primitives.md) | [Primitives](docs/adr/en/0001-minimal-canonical-primitives.md) | Proposed |
| 0002 | [数据分层](docs/adr/zh/0002-layered-data-architecture.md) | [Data Layers](docs/adr/en/0002-layered-data-architecture.md) | Proposed |
| 0003 | [一切皆扩展](docs/adr/zh/0003-microkernel-extension-architecture.md) | [Extensions](docs/adr/en/0003-microkernel-extension-architecture.md) | Draft |
| 0004 | [Agentic 接入](docs/adr/zh/0004-agentic-ingestion-state-machine.md) | [Agentic Ingestion](docs/adr/en/0004-agentic-ingestion-state-machine.md) | Proposed |
| 0005 | [Agentic 使用](docs/adr/zh/0005-minimal-agentic-consumption-search.md) | [Agentic Consumption](docs/adr/en/0005-minimal-agentic-consumption-search.md) | Proposed |
| 0006 | [Core 边界](docs/adr/zh/0006-core-extension-boundary.md) | [Core Boundary](docs/adr/en/0006-core-extension-boundary.md) | Draft |
| 0007 | [自我进化](docs/adr/zh/0007-self-evolution-agent-issue.md) | [Self-Evolution](docs/adr/en/0007-self-evolution-agent-issue.md) | Draft |

## HTML Preview

![preview](docs/assets/preview.png)

The repository is private, so GitHub Pages is not available. Clone and open `review/index.html` in a browser.

## Build

After editing any ADR, regenerate the page:

```
python3 tools/build_review.py
```
