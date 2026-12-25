# ADR-0003: 一切皆扩展

Draft，2026-12-25

## 背景

数据源和处理方式变化很快，写死在内核里难以维护。但如果扩展可以随意定义数据结构，系统很快会失控。

## 决策

每一次数据流转是一个扩展。数据模型由内核约定，扩展不能修改。

流转是自由的，节点是固定的。

## 扩展：一次流转

| 扩展 | 输入 | 输出 |
|---|---|---|
| `wechat -> L0` | 微信 | 导出的 zip |
| `L0:wechat -> L1` | 微信 zip | Message、Media、Entity |
| `L1 -> View:search` | 全部原语 | 检索索引 |
| `L1:Document -> View:health` | 体检报告 | 体检指标 |

每个扩展只声明四件事：名称、输入、输出、版本。

## 数据模型

扩展只能按已有的约定读写数据：原语见 [ADR-0001](0001-minimal-canonical-primitives.md)，L0、L1 与 View 见 [ADR-0002](0002-layered-data-architecture.md)。
