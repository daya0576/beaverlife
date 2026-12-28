"""View:search extension backed by SQLite FTS5 exposing search and get (ADR-0005)."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from typing import Any

from beaverlife.core.extension import LiveQuery, ViewContext, ViewExtension, tool
from beaverlife.core.models import (
    Document,
    Entity,
    Media,
    Message,
    Primitive,
    ValidationError,
    primitive_to_dict,
)

CJK_CHAR_RE = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff])")
CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")


def segment_for_index(text: str) -> str:
    """Space-separate CJK ideographs while preserving Latin/digit tokens for unicode61 FTS5."""
    return CJK_CHAR_RE.sub(r" \1 ", text)


def segment_for_query(query: str) -> str:
    """Convert user query into FTS5 phrase clauses supporting 1..N char CJK and Latin tokens."""
    clauses: list[str] = []
    for token in query.strip().split():
        pos = 0
        for match in CJK_RUN_RE.finditer(token):
            if match.start() > pos:
                non_cjk = token[pos : match.start()].replace('"', '""')
                clauses.append(f'"{non_cjk}"')
            spaced = " ".join(match.group(0))
            clauses.append(f'"{spaced}"')
            pos = match.end()
        if pos < len(token):
            non_cjk = token[pos:].replace('"', '""')
            clauses.append(f'"{non_cjk}"')
    return " ".join(clauses)


def build_snippet(raw_text: str, query: str, max_len: int = 160) -> str:
    compact = " ".join(raw_text.split())
    if len(compact) <= max_len:
        return compact
    terms = [t for t in query.strip().split() if t]
    lower = compact.lower()
    hit_pos = -1
    for term in terms:
        idx = lower.find(term.lower())
        if idx >= 0:
            hit_pos = idx
            break
    if hit_pos < 0:
        return compact[: max_len - 3] + "..."
    start = max(0, hit_pos - max_len // 3)
    end = min(len(compact), start + max_len)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(compact) else ""
    return f"{prefix}{compact[start:end]}{suffix}"


def _extract_indexable_fields(
    item: Primitive,
    entity_labels: dict[str, list[str]],
) -> tuple[str, list[str]]:
    """Return (searchable_text, associated_entity_tokens) for an L1 primitive."""
    entities: list[str] = []

    def add_entity_ref(ref: str) -> None:
        if not ref:
            return
        if ref not in entities:
            entities.append(ref)
        for label in entity_labels.get(ref, ()):
            if label not in entities:
                entities.append(label)

    if isinstance(item, Message):
        add_entity_ref(item.sender)
        for rec in item.recipients:
            add_entity_ref(rec)
        people_str = " ".join(entities)
        raw_text = item.body or f"[{item.thread}]"
        full_text = f"{item.body} {people_str} {item.thread}".strip()
        return raw_text + (f" ({people_str})" if not item.body and people_str else ""), entities

    if isinstance(item, Document):
        struct_str = json.dumps(item.structure, ensure_ascii=False) if item.structure else ""
        parts = [p for p in (item.title, item.text, struct_str) if p]
        return " — ".join(parts[:2]) if len(parts) >= 2 else (parts[0] if parts else ""), entities

    if isinstance(item, Media):
        for person in item.metadata.get("entities", []):
            if isinstance(person, str):
                add_entity_ref(person)
        parts = [p for p in (item.caption, item.place, " ".join(entities)) if p]
        return " | ".join(parts) if parts else item.external_ref, entities

    if isinstance(item, Entity):
        labels = [item.id, item.name, item.account, *item.aliases]
        for lb in labels:
            if lb and lb not in entities:
                entities.append(lb)
        alias_part = f" ({', '.join(item.aliases)})" if item.aliases else ""
        return f"{item.name}{alias_part} [{item.account}]", entities

    return "", entities


def _instant(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        raise ValidationError("Expected an ISO timestamp for live search") from None


class SearchView(ViewExtension):
    """Default v1 search view exposing two-step search and get tools."""

    name = "L1 -> View:search"
    input = "L1"
    output = "View:search"
    version = "0.1.0"

    def _open_db(self, ctx: ViewContext) -> sqlite3.Connection:
        db_path = ctx.view_dir / "index.db"
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def run(self, ctx: ViewContext) -> None:
        entity_labels: dict[str, list[str]] = {}
        for ent in ctx.iter_l1(type_filter="Entity", ordered=False):
            if isinstance(ent, Entity):
                labels = [ent.name, ent.account, *ent.aliases]
                entity_labels[ent.id] = [x for x in labels if x]
                entity_labels[ent.account] = [x for x in labels if x]

        with closing(self._open_db(ctx)) as conn:
            self._build(conn, ctx.iter_l1(ordered=False), entity_labels)

    @staticmethod
    def _build(conn, items, entity_labels):
        conn.execute("PRAGMA synchronous=NORMAL")
        with conn:
            conn.executescript(
                """
                DROP TABLE IF EXISTS search_items;
                DROP TABLE IF EXISTS search_fts;
                CREATE TABLE search_items (
                    rowid INTEGER PRIMARY KEY,
                    id TEXT NOT NULL UNIQUE,
                    type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    time TEXT,
                    entities_lower TEXT NOT NULL,
                    display_text TEXT NOT NULL
                );
                CREATE VIRTUAL TABLE search_fts USING fts5(
                    seg_text,
                    content='',
                    tokenize='unicode61'
                );
                """
            )
            item_batch: list[tuple[Any, ...]] = []
            fts_batch: list[tuple[int, str]] = []
            next_rowid = 1

            for item in items:
                display_text, ent_tokens = _extract_indexable_fields(item, entity_labels)
                extra_blob = display_text
                if isinstance(item, Document) and item.structure:
                    extra_blob = f"{display_text} {json.dumps(item.structure, ensure_ascii=False)}"
                elif isinstance(item, Message):
                    extra_blob = f"{display_text} {' '.join(ent_tokens)} {item.thread}"

                rid = next_rowid
                next_rowid += 1
                item_batch.append(
                    (
                        rid,
                        item.id,
                        item.type,
                        item.source,
                        item.time,
                        "\n".join(t.lower() for t in ent_tokens),
                        display_text,
                    )
                )
                fts_batch.append((rid, segment_for_index(extra_blob)))

                if len(item_batch) >= 5000:
                    conn.executemany(
                        """
                        INSERT INTO search_items (rowid, id, type, source, time, entities_lower, display_text)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        item_batch,
                    )
                    conn.executemany(
                        "INSERT INTO search_fts (rowid, seg_text) VALUES (?, ?)",
                        fts_batch,
                    )
                    item_batch.clear()
                    fts_batch.clear()

            if item_batch:
                conn.executemany(
                    """
                    INSERT INTO search_items (rowid, id, type, source, time, entities_lower, display_text)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    item_batch,
                )
                conn.executemany(
                    "INSERT INTO search_fts (rowid, seg_text) VALUES (?, ?)",
                    fts_batch,
                )

            conn.executescript(
                """
                CREATE INDEX idx_search_type ON search_items(type);
                CREATE INDEX idx_search_source ON search_items(source);
                CREATE INDEX idx_search_time ON search_items(time);
                """
            )

    @tool
    def search(
        self,
        ctx: ViewContext,
        query: str = "",
        *,
        type: str | None = None,
        source: str | None = None,
        entity: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 20,
        live: bool = False,
    ) -> list[dict[str, Any]]:
        if limit < 1 or limit > 200:
            raise ValidationError("search limit must be between 1 and 200")
        if live:
            if not source:
                raise ValidationError("Live search requires a source")
            upper = _instant(until) if until else datetime.now(timezone.utc)
            lower = _instant(since) if since else upper - timedelta(days=1)
            if lower > upper:
                raise ValidationError("since must not be after until")
            items = {}
            labels = {}
            for item in ctx.iter_live(source, LiveQuery(since=lower, until=upper)):
                if isinstance(item, Entity):
                    labels[item.id] = [item.name, item.account, *item.aliases]
                if item.time and (not type or type == item.type):
                    time = _instant(item.time)
                    if lower <= time <= upper:
                        items.setdefault(item.id, item)
                        if len(items) > 5000:
                            raise ValidationError("Too many live candidates. Narrow the time range or search the index.")
            # Use the same tokenizer, ranking and filters without touching the persisted index.
            with closing(sqlite3.connect(":memory:")) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA temp_store=MEMORY")
                self._build(conn, items.values(), labels)
                return self._search(conn, query, type, source, entity, None, None, limit)

        if not (ctx.view_dir / "index.db").exists():
            self.run(ctx)
        with closing(self._open_db(ctx)) as conn:
            return self._search(conn, query, type, source, entity, since, until, limit)

    @staticmethod
    def _search(conn, query, type, source, entity, since, until, limit):
        fts_query = segment_for_query(query) if query and query.strip() else ""
        clauses: list[str] = []
        params: list[Any] = []

        if fts_query:
            sql = """
                SELECT m.id, m.type, m.source, m.time, m.display_text
                FROM search_fts f
                JOIN search_items m ON m.rowid = f.rowid
            """
            clauses.append("search_fts MATCH ?")
            params.append(fts_query)
            order_by = "ORDER BY bm25(search_fts) ASC, COALESCE(m.time, '') DESC"
        else:
            sql = "SELECT m.id, m.type, m.source, m.time, m.display_text FROM search_items m"
            order_by = "ORDER BY COALESCE(m.time, '') DESC, m.id ASC"

        if type:
            clauses.append("m.type = ?")
            params.append(type)
        if source:
            clauses.append("m.source = ?")
            params.append(source)
        if since:
            clauses.append("m.time IS NOT NULL AND m.time >= ?")
            params.append(since)
        if until:
            clauses.append("m.time IS NOT NULL AND m.time <= ?")
            params.append(until)
        if entity:
            clauses.append("INSTR(m.entities_lower, ?) > 0")
            params.append(entity.strip().lower())

        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += f" {order_by} LIMIT ?"
        params.append(limit)

        rows = conn.execute(sql, params).fetchall()

        return [
            {
                "id": row["id"],
                "type": row["type"],
                "source": row["source"],
                "time": row["time"],
                "snippet": (f"[{row['id'].rsplit(':', 1)[-1]}] " if row["source"] == "pi" else "")
                           + build_snippet(row["display_text"], query),
            }
            for row in rows
        ]

    @tool
    def get(
        self,
        ctx: ViewContext,
        id: str,
        *,
        context_messages: int = 3,
        include_binary: bool = False,
        cache_binary: bool = True,
        live: bool = False,
    ) -> dict[str, Any]:
        item = None if live else ctx.get_l1(id)
        if item is None:
            live = True
            rows = list(ctx.iter_live(id.partition(":")[0], LiveQuery(id=id, context=context_messages)))
            item = next((row for row in rows if row.id == id), None)
            if item is None:
                raise ValidationError("Record not found in the live source")
            cache_binary = False

        result = primitive_to_dict(item)

        if isinstance(item, Message) and context_messages > 0:
            if live:
                messages = {m.id: m for m in rows if isinstance(m, Message) and m.thread == item.thread}
                thread_msgs = sorted(messages.values(), key=lambda m: (m.time, m.id))
            else:
                thread_msgs = ctx.list_thread_messages(item.source, item.thread)
            idx = next((i for i, m in enumerate(thread_msgs) if m.id == item.id), -1)
            if idx >= 0:
                start = max(0, idx - context_messages)
                end = min(len(thread_msgs), idx + context_messages + 1)
                result["thread_context"] = [
                    {
                        "id": m.id,
                        "time": m.time,
                        "sender": m.sender,
                        "body": m.body,
                        "attachment_refs": m.attachment_refs,
                    }
                    for m in thread_msgs[start:end]
                ]

        if isinstance(item, Media) and item.external_ref.startswith("l0:"):
            if include_binary or cache_binary:
                data, mime_type = ctx.resolve_blob(item.external_ref)
                effective_mime = item.mime_type or mime_type
                result["mime_type"] = effective_mime
                result["size_bytes"] = len(data)
                if include_binary:
                    result["binary"] = data
                if cache_binary:
                    _, _, inner = item.external_ref.partition("#")
                    cached = ctx.cache_blob(
                        data,
                        mime_type=effective_mime,
                        hint_name=inner or None,
                    )
                    result["blob_path"] = str(cached)

        return result
