# ADR-0006: Core 边界

2026-12-25

## 背景

[ADR-0003](0003-microkernel-extension-architecture.md) 规定每次数据流转都是扩展，必须进一步划清内核边界，避免内核膨胀或各扩展重复造轮子。

## 决策

一项能力只有同时满足「所有扩展都要用、只能有一种实现、与具体数据源无关」三点，才放进 Core；其余全部属于扩展。

| Core | 扩展 |
|---|---|
| 原语（[ADR-0001](0001-minimal-canonical-primitives.md)）与分层契约（[ADR-0002](0002-layered-data-architecture.md)）校验 | 采集并校验外部源数据写入 L0，以及可选实现 `read_blob` 按需取原文件 |
| L0 与 L1 存储、指纹、确定性去重更新、分配独立 View 目录、二进制读取委托 | 把 L0 解析成 L1 原语 |
| 流转图注册、版本记录、级联执行与按版本局部重算（[ADR-0003](0003-microkernel-extension-architecture.md)） | 从 L1 或上游 View 生成派生 View |
| 持久化状态机运行底座、动作门禁、失败原地恢复与标准接入工具（[ADR-0004](0004-agentic-ingestion-state-machine.md)） | 数据源自己的状态、硬校验关卡与引导提示词 |
| 隔离的凭证保管与本地带外录入入口 | 只读取归属自己数据源的凭证 |
| 工具注册与路由 | View 声明暴露的消费工具（[ADR-0005](0005-minimal-agentic-consumption-search.md)） |
