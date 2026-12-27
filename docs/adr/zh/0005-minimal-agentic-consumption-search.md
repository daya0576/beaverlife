# ADR-0005: Agentic 使用

2026-12-25

## 背景

消费数据的智能体不需要耦合 L0 和 L1 的存储细节（见 [ADR-0002](0002-layered-data-architecture.md)）。暴露重叠工具越多越容易选错；但如果只返回摘要片段，又无法查看完整上下文与原始文件。

## 决策

智能体只通过 View 使用数据。第一阶段由 `View:search` 暴露两个工具：`search` 与 `get`。智能体不能直接修改记录，但可通过 `search` 的 `update` 参数触发[增量同步](0010-l0-references-and-incremental-sync.md)。

| View | 暴露的工具 | 阶段 |
|---|---|---|
| `View:search` | `search`、`get` | 第一阶段 |
| `View:entity` | 供其他视图依赖或查询 | 后续按需 |
| `View:health` | 如 `health_metrics` | 后续按需 |

## `search` 与 `get`

| 工具 | 输入 | 输出 |
|---|---|---|
| `search` | 查询词；可选过滤：原语类型、时间范围、实体、来源 | 稳定 ID（见 [ADR-0001](0001-minimal-canonical-primitives.md)）、原语类型、时间、来源、摘要片段 |
| `get` | 稳定 ID；可选会话上下文条数 | 完整标准化记录、相邻会话上下文，以及由内核代拉的二进制流或本地缓存文件路径（见 [ADR-0006](0006-core-extension-boundary.md)） |
