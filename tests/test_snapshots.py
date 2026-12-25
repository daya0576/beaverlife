from email.message import EmailMessage
from io import BytesIO
import sqlite3
from unittest.mock import patch

import pytest

from beaverlife.core.kernel import Kernel
from beaverlife.extensions import register_builtin_extensions


@pytest.fixture
def kernel(tmp_path):
    app = Kernel(tmp_path / "data")
    register_builtin_extensions(app)
    yield app
    app.close()


def test_messages_snapshot_includes_wal_and_attributed_text(kernel, tmp_path):
    path = tmp_path / "chat.db"
    db = sqlite3.connect(path)
    db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE message(guid, date, text, attributedBody, is_from_me, handle_id, service);
        CREATE TABLE handle(id);
        CREATE TABLE chat(guid);
        CREATE TABLE chat_message_join(chat_id, message_id);
        CREATE TABLE chat_handle_join(chat_id, handle_id);
        CREATE TABLE attachment(filename, mime_type);
        CREATE TABLE message_attachment_join(message_id, attachment_id);
        INSERT INTO handle VALUES ('alice'), ('bob');
        INSERT INTO chat VALUES ('group');
        INSERT INTO chat_handle_join VALUES (1,1), (1,2);
        INSERT INTO message VALUES ('one', 700000000, 'first', null, 0, 1, 'SMS');
        INSERT INTO chat_message_join VALUES (1,1), (1,2);
        INSERT INTO attachment VALUES ('~/Library/Messages/Attachments/test.png', 'image/png');
        INSERT INTO message_attachment_join VALUES (1,1);
    ''')
    body = ("typedstream " + "x" * 33000).encode()
    blob = b"NSString\x01\x94\x84\x01+\x82" + len(body).to_bytes(4, "little") + body + b"\x86"
    db.execute("INSERT INTO message VALUES ('two',700000001000000000,null,?,1,0,'iMessage')", (blob,))
    db.commit()
    try:
        result = kernel.act("imessage", "import", {"path": str(path)})
        assert result["category"] == "idle", result
        assert kernel.act(result["pipeline_id"], "sync")["l0_count"] == 1
    finally:
        db.close()
    path.unlink()
    kernel.recompute(force=True)
    hit = kernel.call_tool("search", query="typedstream", source="imessage")[0]
    item = kernel.call_tool("get", id=hit["id"])
    assert item["time"] == "2023-03-08T20:26:41+00:00"
    assert item["body"] == body.decode()
    assert item["recipients"] == ["alice", "bob"]
    assert item["thread_context"][0]["sender"] == "alice"
    assert kernel.store.get_l1("imessage:one").metadata["attachments"][0]["name"] == "test.png"


def test_mail_incremental_emlx_and_mime_attachment(kernel, tmp_path):
    folder = tmp_path / "Inbox.mbox" / "Messages"
    folder.mkdir(parents=True)
    mail = EmailMessage()
    mail["From"] = "Alice <alice@example.org>"
    mail["To"] = "bob@example.org"
    mail["Subject"] = "Résumé"
    mail["Date"] = "Wed, 12 Nov 2025 00:30:00 +0800"
    mail["Message-ID"] = "<abc@example.org>"
    mail.set_content("<style>hidden</style><p>Forecast &amp; outlook</p>", subtype="html")
    mail.add_attachment(b"abc", maintype="application", subtype="pdf", filename="summary.pdf")
    raw = mail.as_bytes()
    message = folder / "1.emlx"
    message.write_bytes(str(len(raw)).encode() + b"\n" + raw + b"<plist>not body</plist>")
    pipeline = kernel.start_pipeline("apple-mail", {"path": str(folder.parent)})["pipeline_id"]
    assert kernel.act(pipeline, "import")["category"] == "idle"
    assert kernel.act(pipeline, "sync")["data"]["stats"]["added"] == 0
    (folder / "reply.eml").write_bytes(b"From: bob@example.org\nReferences: <abc@example.org>\n\nReply")
    assert kernel.act(pipeline, "sync")["l0_count"] == 2
    message.unlink()
    kernel.recompute(force=True)
    hits = kernel.call_tool("search", query="outlook", source="apple-mail")
    item = kernel.call_tool("get", id=hits[0]["id"])
    assert item["time"] == "2025-11-11T16:30:00+00:00"
    assert item["body"] == "Résumé\n\nForecast & outlook"
    assert len(item["thread_context"]) == 2
    assert kernel.call_tool("get", id=item["attachment_refs"][0], include_binary=True)["binary"] == b"abc"


def test_missing_mail_can_resume_with_corrected_input(kernel, tmp_path):
    result = kernel.act("apple-mail", "import", {"path": str(tmp_path / "missing")})
    assert result["category"] == "failed"
    assert str(tmp_path) not in result["error_reason"]
    assert kernel.act("apple-mail", "resume")["category"] == "waiting"
    path = tmp_path / "example.eml"
    path.write_bytes(b"From: =?utf-8?q?Al=0Aice?= <test@example.org>\n\nRetained")
    assert kernel.act("apple-mail", "import", {"path": str(path)})["category"] == "idle"
    assert kernel.call_tool("search", query="Retained", source="apple-mail")


def test_feed_validates_before_archiving_and_updates_by_guid(kernel):
    rss = b'''<rss><channel><item><title>Version</title><guid>one</guid><link>https://example.org/1</link>
        <pubDate>Tue, 22 Dec 2026 10:19:41 +0800</pubDate>
        <description><![CDATA[<p>Original</p>]]></description></item></channel></rss>'''
    atom = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Version</title><id>one</id>
        <link href="https://example.org/1"/><published>2026-12-22T02:19:41Z</published>
        <content type="html">&lt;p&gt;Revised&lt;/p&gt;</content></entry></feed>'''
    with patch("beaverlife.extensions.rss.urlopen", side_effect=map(BytesIO, [b"<html/>", rss, rss, atom])) as fetch:
        assert kernel.act("rss", "import")["category"] == "failed"
        assert kernel.store.count_l0("rss") == 0
        kernel.act("rss", "resume")
        assert kernel.act("rss", "import")["category"] == "idle"
        assert fetch.call_args.args[0].full_url == "https://changchen.me/atom.xml"
        assert kernel.act("rss", "sync")["l0_count"] == 1
        assert kernel.act("rss", "sync")["l0_count"] == 2
    assert kernel.store.count_l1("rss") == 1
    item = kernel.call_tool("get", id=kernel.call_tool("search", query="revised")[0]["id"])
    assert item["structure"]["url"] == "https://example.org/1"
    assert item["text"] == "Revised"
    assert len(item["provenance_refs"]) == 2
