# ADR-0010: L0 Refs & Delta Sync

2026-12-27

1. **L0 references**: Each connection either archives raw data or references its source, never both. For references the UI shows the target instead of an archive size.
2. **Incremental sync**: Scheduled jobs and queries trigger the same sync. The source reads changes, L1 merges records by stable ID, and the view updates only affected index entries. All queries read the same index.

```text
L0    Archive / Reference
               ↓
L1         Normalize
               ↓
View         Search
               ↓
             Agent
```

Each connection resumes from its last successful checkpoint. Keywords, time ranges and result limits narrow the search, not the sync.

## When to sync

| Query | Order of operations |
|---|---|
| `query(update=False)` | Search the current index without triggering a sync (default). |
| `query(update=True)` | Wait for sync and indexing to finish, then search. Report an error on failure. |
| `query(update=Lazy)` | Return results from the current index, then sync in the background. |

For example, the last sync ran at 09:00 and a code arrived by text at 09:03. At 09:04, use `search` to find texts from the last five minutes. Only `True` returns the code on that first search. With `Lazy`, an ordinary search also finds it once the background sync finishes.
