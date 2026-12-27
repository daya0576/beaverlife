"""Offline conversion of legacy snapshot connections. Back up the store before --apply."""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path

from beaverlife.core.kernel import Kernel
from beaverlife.core.models import ValidationError
from beaverlife.extensions import register_builtin_extensions
from beaverlife.extensions.apple_mail import _files, _locator, _name
from beaverlife.extensions.reference import reference_path


KINDS = {"imessage": "chat_db", "apple-mail": "mail", "immich": "metadata"}


def _mail_locations(db, old, record):
    # ZIP members were named by the hash of the entire original EML(X). Only
    # switch an attachment to a file whose bytes match that original exactly.
    wanted = set()
    for (link,) in db.execute("""
        SELECT json_extract(payload_json, '$.external_ref') FROM l1_primitives
        WHERE source='apple-mail' AND type='Media'
    """):
        ref, _, part = link.partition('#')
        if ref in old:
            wanted.add(part.rpartition('/')[0])
    locations = {}
    root = reference_path(record)
    for file in _files(root):
        if not wanted:
            break
        name = _name(file, file.read_bytes())
        if name in wanted:
            locations[name] = _locator(root, file)
            wanted.remove(name)
    if wanted:
        raise ValidationError('Mail originals are missing or changed; keep the archives.')
    return locations


def _relink(db, source, replacements, locations):
    rows = db.execute("""
        SELECT id, provenance_json, CASE WHEN type='Media' THEN json_extract(payload_json, '$.external_ref') END
        FROM l1_primitives WHERE source=?
    """, (source,))
    while batch := rows.fetchmany(2000):
        updates, media = [], []
        for key, refs, link in batch:
            current = json.loads(refs)
            if not any(ref in replacements for ref in current):
                continue
            mapped = list(dict.fromkeys(replacements.get(ref, ref) for ref in current))
            updates.append((json.dumps(mapped), key))
            if link:
                ref, _, part = link.partition('#')
                if ref in replacements:
                    if source == 'apple-mail':
                        part = locations[part.rpartition('/')[0]] + '/' + part
                    media.append((replacements[ref] + '#' + part, key))
        db.executemany('UPDATE l1_primitives SET provenance_json=? WHERE id=?', updates)
        db.executemany("UPDATE l1_primitives SET payload_json=json_set(payload_json,'$.external_ref',?) WHERE id=?", media)


def migrate(kernel, *, apply=False):
    store = kernel.store
    db = store._conn
    if store._in_tx:
        raise ValidationError('Migration needs an idle store.')
    files = {}
    retired = set()
    with store.transaction():
        db.execute('BEGIN IMMEDIATE')
        for source, kind in KINDS.items():
            ext = kernel._sources[source]
            transform, = kernel._transforms_by_source[source]
            replacements, locations = {}, {}
            for pipe in store.list_pipelines(source=source):
                records = [store.get_l0(ref) for ref in pipe.l0_refs]
                old = [r for r in records if r.blob_relpath]
                if not old:
                    continue
                if pipe.category != 'idle' or pipe.state != 'done':
                    raise ValidationError('Finish pending imports before migration.')
                for item in old:
                    path = store.l0_blob_path(item)
                    if (item.metadata.get('archive_kind') != kind or item.ref in replacements
                            or not store.is_l0_processed(transform.name, item.ref, transform.version)
                            or item.blob_relpath != f'{item.fingerprint[:2]}/{item.fingerprint}'
                            or path.resolve() != path.absolute() or not path.is_file()):
                        raise ValidationError('Unrecognized, shared or unprocessed archive; migration cancelled.')
                    with path.open('rb') as handle:
                        if hashlib.file_digest(handle, 'sha256').hexdigest() != item.fingerprint:
                            raise ValidationError('Archive checksum mismatch.')
                    files[item.blob_relpath] = path
                ctx = kernel._make_source_ctx(source, dict(pipe.data), pipeline_refs=pipe.l0_refs)
                ext.capture(ctx)
                target, = ctx.written_l0_refs
                if any(r.external_uri and r.ref != target for r in records):
                    raise ValidationError('Ambiguous reference; migration cancelled.')
                record = store.get_l0(target)
                if source == 'apple-mail':
                    locations.update(_mail_locations(db, {r.ref for r in old}, record))
                if source == 'immich' and not store.reference_checkpoint(target):
                    # Reuse the last successful metadata scan, not a new partial scan.
                    state = {}
                    for item in sorted(old, key=lambda r: r.captured_at):
                        with store.l0_blob_path(item).open('rb') as archive:
                            if json.loads(next(archive))['server'] != record.metadata['server']:
                                raise ValidationError('Immich server changed.')
                            for line in archive:
                                state[json.loads(line)['id']] = hashlib.sha256(line).hexdigest()
                    store.save_reference_checkpoint(target, state)
                replacements.update({r.ref: target for r in old})
                store.mark_l0_processed(transform.name, target, transform.version)
                db.execute('UPDATE ingestion_pipelines SET l0_refs_json=?, extension_version=? WHERE pipeline_id=?',
                           (json.dumps([target]), ext.version, pipe.pipeline_id))
            if replacements:
                _relink(db, source, replacements, locations)
                retired.update(replacements)
        if retired:
            db.execute('CREATE TEMP TABLE retired(ref TEXT PRIMARY KEY)')
            db.executemany('INSERT INTO retired VALUES (?)', [(ref,) for ref in retired])
            for query in (
                'SELECT 1 FROM ingestion_pipelines, json_each(l0_refs_json) WHERE value IN retired',
                'SELECT 1 FROM l1_primitives, json_each(provenance_json) WHERE value IN retired',
                "SELECT 1 FROM l1_primitives WHERE type='Media' AND substr(json_extract(payload_json,'$.external_ref'),"
                "1,instr(json_extract(payload_json,'$.external_ref'),'#')-1) IN retired",
            ):
                if db.execute(query).fetchone():
                    raise ValidationError('Archive still in use; migration cancelled.')
            db.execute('DELETE FROM processed_l0_runs WHERE l0_ref IN retired')
            db.execute('DELETE FROM l0_records WHERE ref IN retired')
            db.execute('DROP TABLE retired')
        if not apply:
            db.rollback()
    # Commit all links before deleting any file. Content-addressed blobs may be shared.
    if apply:
        for rel, path in files.items():
            if not db.execute('SELECT 1 FROM l0_records WHERE blob_relpath=?', (rel,)).fetchone():
                path.unlink()
    return len(retired)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--apply', action='store_true', help='Convert connections and delete their obsolete archive files')
    args = parser.parse_args()
    if not (args.home / 'core.db').is_file():
        parser.error('Choose an existing store.')
    with closing(Kernel(args.home.resolve())) as app:
        register_builtin_extensions(app)
        print('Retired archives:' if args.apply else 'Would retire:', migrate(app, apply=args.apply))
