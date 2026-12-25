# ADR-0003: 一切皆扩展

2026-12-25

## 背景

数据源和处理方式变化很快，写死在内核里难以维护。但如果扩展能随意定义节点或绕过数据契约，系统很快会失控。

## 决策

每一次数据流转是一个扩展。流转是自由的，节点（见 [ADR-0002](0002-layered-data-architecture.md)）与原语（见 [ADR-0001](0001-minimal-canonical-primitives.md)）是固定的。

## 流转图

| 扩展 | 输入 | 输出 |
|---|---|---|
| `wechat -> L0` | `source:wechat` | `L0:wechat` |
| `L0:wechat -> L1` | `L0:wechat` | `L1` |
| `L1 -> View:entity` | `L1` | `View:entity` |
| `L1 -> View:search` | `L1`（可选附加 `View:*`） | `View:search` |

每个扩展只声明四件事：`name`、`input`、`output`、`version`。通过 `output` 与 `input` 首尾匹配自动拼成有向无环图，按拓扑顺序执行，并在 `version` 变化时局部重算受影响的下游。

历史导入与日常增量同步共用同一套流转图：新增 L0 条目只触发增量解析与视图更新，扩展 `version` 变化时再重算受影响的下游。
