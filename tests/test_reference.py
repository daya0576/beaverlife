"""The same reference supplies stored and live reads without snapshotting the original."""

from contextlib import closing
from datetime import datetime, timezone
from email.message import EmailMessage
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch
from zipfile import ZipFile

import pytest

from beaverlife.cli import main
from beaverlife.core.kernel import Kernel
from beaverlife.core.models import ValidationError
from beaverlife.extensions import register_builtin_extensions
from beaverlife.extensions.imessage import APPLE_EPOCH
from beaverlife.ui import _flow_rows, build_snapshot
from beaverlife.migrate_references import migrate


@pytest.fixture
def kernel(tmp_path):
    with closing(Kernel(tmp_path / 'store')) as app:
        register_builtin_extensions(app)
        yield app


def messages(path):
    db = sqlite3.connect(path)
    db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE message(guid, date, text, is_from_me, handle_id);
        CREATE TABLE handle(id);
        CREATE TABLE chat(guid);
        CREATE TABLE chat_message_join(chat_id, message_id);
        INSERT INTO handle VALUES ('alice');
        INSERT INTO chat VALUES ('thread');
        INSERT INTO chat_message_join VALUES (1,1), (1,2);
        INSERT INTO message VALUES ('old', 700000000, 'old message', 0, 1);
    ''')
    return db


def test_live_sms_in_wal_and_get_do_not_advance_sync(kernel, tmp_path, capsys):
    path = tmp_path / 'messages.db'
    with closing(messages(path)) as db:
        pipe = kernel.act('imessage', 'import', {'path': str(path)})
        assert pipe['category'] == 'idle'
        before = kernel.store.get_pipeline(pipe['pipeline_id'])
        ref, = pipe['l0_refs']
        cursor = kernel.store.reference_checkpoint(ref)
        now = datetime.now(timezone.utc)
        stamp = int((now - APPLE_EPOCH).total_seconds()) * 10**9
        db.execute("INSERT INTO message VALUES ('new', ?, 'Your code 482913', 0, 1)", (stamp,))
        db.commit()
        assert not kernel.call_tool('search', query='482913')
        index = kernel.home / 'views/search/index.db'
        modified = index.stat().st_mtime_ns
        with patch.object(Kernel, 'recompute', side_effect=AssertionError('unexpected rebuild')):
            assert main(['--home', str(kernel.home), 'search', '--live', '--source', 'imessage',
                         '--entity', 'ali', 'code']) == 0
            result, = json.loads(capsys.readouterr().out)['results']
            assert result['id'] == 'imessage:new'
            assert set(result) == {'id', 'type', 'time', 'source', 'snippet'}
            item = kernel.call_tool('get', id=result['id'])
            assert item['body'] == 'Your code 482913'
            assert [m['id'] for m in item['thread_context']] == ['imessage:old', 'imessage:new']
            assert not kernel.call_tool('search', live=True, source='imessage', since='2023-01-01',
                                        until='2023-03-08T21:26:39+01:00')
        assert kernel.store.reference_checkpoint(ref) == cursor
        assert kernel.store.get_pipeline(pipe['pipeline_id']) == before
        assert kernel.store.get_l1(result['id']) is None
        assert index.stat().st_mtime_ns == modified
        assert kernel.act('imessage', 'sync')['l0_refs'] == [ref]
        assert kernel.store.reference_checkpoint(ref)['rowid'] == 2
        assert kernel.call_tool('search', query='482913') == [result]
        db.execute("UPDATE message SET text='changed' WHERE guid='new'")
        db.commit()
        kernel.recompute(force=True)
        assert kernel.call_tool('get', id=result['id'], live=True)['body'] == 'changed'
        assert kernel.call_tool('get', id=result['id'])['body'] == 'Your code 482913'
    path.unlink()
    with pytest.raises(ValidationError, match='live source'):
        kernel.call_tool('search', live=True, source='imessage')
    assert kernel.call_tool('search', query='482913') == [result]


def test_live_requires_a_synced_supported_source(kernel, tmp_path):
    path = tmp_path / 'chat.db'
    with closing(messages(path)):
        kernel.start_pipeline('imessage', {'path': str(path)})
        for source in (None, 'wechat', 'imessage'):
            with pytest.raises(ValidationError):
                kernel.call_tool('search', source=source, live=True)
    assert not (kernel.home / 'views/search/index.db').exists()


def write_mail(path, subject, date, *, attachment=False):
    mail = EmailMessage()
    mail['From'] = 'Alice <alice@example.org>'
    mail['To'] = 'Bob <bob@example.org>'
    mail['Subject'] = subject
    mail['Message-ID'] = f'<{subject}@example.org>'
    mail['Date'] = date
    mail.set_content('A token in the body')
    if attachment:
        mail.add_attachment(b'bytes', maintype='application', subtype='pdf', filename='a.pdf')
    raw = mail.as_bytes()
    path.write_bytes(str(len(raw)).encode() + b'\n' + raw)
    return path.read_bytes()


def test_mail_live_scopes_index_uses_bodies_and_keeps_ids(kernel, tmp_path):
    root = tmp_path / 'Mail'
    inbox = root / 'V10/Inbox'
    inbox.mkdir(parents=True)
    index = root / 'V10/MailData/Envelope Index'
    index.parent.mkdir()
    with closing(sqlite3.connect(index)) as db:
        db.executescript('''
            CREATE TABLE messages(date_sent, date_received, deleted);
            INSERT INTO messages VALUES (100,100,0), (1767225600,1767225600,0), (1767225600,1767225600,1);
        ''')
    write_mail(inbox / '1.emlx', 'old', 'Thu, 01 Jan 1970 00:01:40 +0000')
    pipe = kernel.act('apple-mail', 'import', {'path': str(root)})
    assert pipe['l0_bytes'] == 0
    date = 'Thu, 01 Jan 2026 00:00:00 +0000'
    write_mail(inbox / '2.partial.emlx', 'current', date, attachment=True)
    write_mail(inbox / '3.emlx', 'deleted', date)
    options = dict(source='apple-mail', query='token', since='2026-01-01T08:00:00+08:00')
    with patch.object(Path, 'read_bytes', autospec=True, side_effect=Path.read_bytes) as reads:
        result, = kernel.call_tool('search', live=True, **options)
        assert reads.call_count == 1
    assert 'current' in result['snippet']
    detail = kernel.call_tool('get', id=result['id'])
    assert detail['metadata']['partial']
    media = kernel.call_tool('get', id=detail['attachment_refs'][0], include_binary=True)
    assert media['binary'] == b'bytes' and 'blob_path' not in media
    assert str(root) not in json.dumps(detail)
    assert kernel.store.count_l1('apple-mail') == 1
    assert kernel.act('apple-mail', 'sync')['l0_count'] == 1
    assert kernel.store.get_l1(result['id']).body == detail['body']
    assert kernel.act('apple-mail', 'sync')['data']['stats']['added'] == 0


def test_archive_conversion_checks_attachments_and_keeps_ids(kernel, tmp_path):
    root = tmp_path / 'account'
    root.mkdir()
    raw = write_mail(root / '1.emlx', 'original', 'Thu, 01 Jan 2026 00:00:00 +0000', attachment=True)
    bundle = tmp_path / 'mail.zip'
    with ZipFile(bundle, 'w') as archive:
        archive.writestr(sha256(raw).hexdigest() + '.emlx', raw)
    legacy, _ = kernel.store.put_l0_file('apple-mail', bundle, metadata={'archive_kind': 'mail'})
    pipe = kernel.start_pipeline('apple-mail', {'path': str(root)})
    row = kernel.store.get_pipeline(pipe['pipeline_id'])
    row.l0_refs = [legacy.ref]
    row.state, row.category = 'done', 'idle'
    kernel.store.save_pipeline(row)
    kernel.recompute(force=True)
    old_path = kernel.store.l0_blob_path(legacy)
    (root / '1.emlx').unlink()
    write_mail(root / '2.emlx', 'next', 'Fri, 02 Jan 2026 00:00:00 +0000')
    with pytest.raises(ValidationError, match='originals'):
        migrate(kernel, apply=True)
    assert old_path.exists() and kernel.store.list_l0('apple-mail') == [legacy]
    (root / '1.emlx').write_bytes(raw)
    assert migrate(kernel) == 1 and old_path.exists()
    assert kernel.store.list_l0('apple-mail') == [legacy]
    assert migrate(kernel, apply=True) == 1 and not old_path.exists()
    assert migrate(kernel, apply=True) == 0
    hit, = kernel.call_tool('search', query='original', type='Message')
    old, = kernel.call_tool('get', id=hit['id'])['attachment_refs']
    assert kernel.call_tool('get', id=old, include_binary=True)['binary'] == b'bytes'
    status = kernel.act(row.pipeline_id, 'sync')
    assert status['category'] == 'idle', status.get('error_reason')
    kernel.recompute(force=True)
    assert kernel.store.count_l1('apple-mail') == 3
    hit, = kernel.call_tool('search', query='original', type='Message')
    old, = kernel.call_tool('get', id=hit['id'])['attachment_refs']
    assert kernel.call_tool('get', id=old, include_binary=True)['binary'] == b'bytes'
    snapshot = build_snapshot(kernel.home, read_only=True)
    flow = snapshot['pipelines'][0]['connections'][0]['flow']
    assert (flow['count'], flow['references']) == (1, 1)
    assert flow['target'] == 'Local mailbox'
    assert snapshot['totals']['l0_archives'] == 0
    assert snapshot['totals']['l0_references'] == 1
    rows = _flow_rows(kernel.home, {'type': ['Archive'], 'pipeline': [row.pipeline_id], 'platform': ['macOS']})
    assert {r['kind'] for r in rows} == {'reference'}
    assert str(root) not in json.dumps(rows)
