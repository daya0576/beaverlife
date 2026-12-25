# beaverlife：架构决策记录

## 愿景

随着 AI 能力越来越强，精心设计的记忆系统往往不如把高保真的原始数据直接交给 AI。本系统把个人的全部数据（照片、聊天、邮件、体检报告等文档）作为上下文，交给上层 Agent 使用。系统不替 AI 做有损的记忆压缩，只负责保真地收集、极简地抽象、可靠地暴露。

## 索引

| ID | 标题 | 状态 |
|---|---|---|
| [ADR-0001](0001-minimal-canonical-primitives.md) | 核心原语 | Proposed |
| [ADR-0002](0002-layered-data-architecture.md) | 数据分层 | Proposed |
| [ADR-0003](0003-microkernel-extension-architecture.md) | 一切皆扩展 | Draft |
| [ADR-0004](0004-agentic-ingestion-state-machine.md) | Agentic 接入 | Proposed |
| [ADR-0005](0005-minimal-agentic-consumption-search.md) | Agentic 使用 | Proposed |
| [ADR-0006](0006-core-extension-boundary.md) | Core 边界 | Draft |
| [ADR-0007](0007-self-evolution-agent-issue.md) | 自我进化 | Draft |
