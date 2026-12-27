# ADR-0010：L0 引用与实时查询

2026-12-27

1. **L0 引用**：每个连接只选一种方式：保存原始归档，或直接引用上游。引用模式不保留归档，界面显示引用对象。
2. **实时查询**：`search` 默认查已同步的记录。对支持实时读取的数据源，传入 `live=True` 即可查上游。两种方式返回相同格式的记录，实时查询不写入 L1。

```text
L0    Archive / Reference
               ↓
L1         Normalize
          ↙         ↘
       Stored      Live
          ↘         ↙
View         Search
               ↓
             Agent
```

## 查询示例

09:00 同步，09:03 收到验证码短信。09:04 查最近五分钟的短信：

```text
q = {source: "imessage", since: "08:59"}

search(q)             # → []
search(q, live=True)  # → ["验证码 482913"]
```
