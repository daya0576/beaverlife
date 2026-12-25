# ADR-0005: Agentic 使用

Proposed，2026-12-25

## 背景

使用数据的 Agent 不需要了解 L0 和 L1 的细节。暴露的工具越多，Agent 越容易选错，维护成本也越高。

## 决策

Agent 只通过 View 使用数据。每个 View 可以声明自己暴露的工具，v1 只有一个：`View:search` 暴露 `search`。

| View | 暴露的工具 | 阶段 |
|---|---|---|
| `View:search` | `search` | v1 |
| `View:health` | 如 `health_metrics` | 以后按需 |
| `View:timeline` | 如 `timeline` | 以后按需 |

新增一个工具，就是新增一个 View，并且需要真实的使用需求。

## search

| 项 | 说明 |
|---|---|
| 输入 | 查询；可选过滤：原语类型、时间范围、实体、来源 |
| 输出 | 稳定 ID、原语类型、时间、来源、片段、指向 L1 和 L0 的引用 |
| 只读 | 不修改任何数据 |
