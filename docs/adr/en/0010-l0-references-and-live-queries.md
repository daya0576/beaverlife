# ADR-0010: L0 Refs & Live Queries

2026-12-27

1. **L0 references**: Each connection either archives raw data or references its source, never both. For references the UI shows the target instead of an archive size.
2. **Live queries**: `search` reads synced records by default. For sources that support live reads, pass `live=True` to query the source. Both modes return the same record format. Live queries do not write to L1.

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

## Example query

The last sync ran at 09:00. A code arrived at 09:03. At 09:04, search the last five minutes of texts:

```text
q = {source: "imessage", since: "08:59"}

search(q)             # → []
search(q, live=True)  # → ["Code 482913"]
```
