from email.message import EmailMessage
from io import BytesIO, TextIOWrapper
import json
import sqlite3
from unittest.mock import patch

import pytest

from beaverlife.core.extension import IngestionError
from beaverlife.core.kernel import Kernel
from beaverlife.extensions import register_builtin_extensions


@pytest.fixture
def kernel(tmp_path):
    app = Kernel(tmp_path / "data")
    register_builtin_extensions(app)
    yield app
    app.close()


def test_web_page_revisions_replay_and_url_identity(kernel):
    url = "https://example.org/profile"
    first = kernel.start_pipeline("web", {"url": url})["pipeline_id"]
    second = kernel.start_pipeline("web", {"url": url + "2"})["pipeline_id"]
    raw = b"<title>A &amp; B</title><nav>Menu</nav><main><h1>Work</h1><p>Original</p></main><footer>Other</footer>"
    changed = raw.replace(b"Original", b"Updated")
    with patch("beaverlife.extensions.web._download",
               side_effect=[(body, "utf-8") for body in (raw, raw, raw + b"<!--nonce-->", changed, raw)]):
        assert kernel.act(first, "import")["category"] == "idle"
        assert kernel.act(second, "import")["category"] == "idle"
        assert kernel.act(first, "sync")["l0_count"] == 1
        assert kernel.act(first, "sync")["l0_count"] == 2
        assert len(kernel.call_tool("search", source="web", query="Updated")) == 1
        assert kernel.act(first, "sync")["l0_count"] == 3
        assert kernel.act(first, "sync", {"url": url + "3"})["category"] == "failed"
    duplicate = kernel.start_pipeline("web", {"url": url})["pipeline_id"]
    with patch("beaverlife.extensions.web._download", return_value=(raw, "utf-8")):
        assert kernel.act(duplicate, "import")["category"] == "failed"
    kernel.recompute(force=True)
    hits = kernel.call_tool("search", source="web", query="Original")
    assert len(hits) == 2
    items = [kernel.call_tool("get", id=hit["id"]) for hit in hits]
    page, = [item for item in items if item["structure"]["url"] == url]
    assert page["title"] == "A & B"
    assert page["text"] == "Work\nOriginal"
    assert len(page["provenance_refs"]) == 3


def test_web_browser_clip_requires_matching_page_and_only_visible_fields(kernel):
    url = "https://example.org/profile"
    clip = {"url": url, "title": "Profile", "text": "Experience"}
    target = kernel.start_pipeline("web", {"url": url, "mode": "browser"})["pipeline_id"]
    for extra in ({"url": url + "/authwall"}, {"title": "Sign in"}, {"text": " "}, {"cookie": "no"}):
        with patch("sys.stdin", TextIOWrapper(BytesIO(json.dumps(clip | extra).encode()))):
            assert kernel.act(target, "import")["category"] == "failed"
            assert kernel.store.count_l0("web") == 0
            kernel.act(target, "resume")
    with patch("sys.stdin", TextIOWrapper(BytesIO(json.dumps(clip).encode()))):
        assert kernel.act(target, "import")["category"] == "idle"
    assert "Experience" not in str(kernel.status(target)["data"])
    assert len(kernel.call_tool("search", source="web", query="Experience")) == 1


def test_web_rejects_credentials_redirects_and_empty_shells(kernel):
    with pytest.raises(IngestionError):
        kernel.start_pipeline("web", {"url": "https://user:secret@example.org/"})
    target = kernel.start_pipeline("web", {"url": "https://example.org/"})["pipeline_id"]
    with patch("beaverlife.extensions.web.HTTPSConnection") as conn:
        response = conn.return_value.getresponse.return_value.__enter__.return_value
        response.status = 302
        assert kernel.act(target, "import")["category"] == "failed"
        response.read.assert_not_called()
        kernel.act(target, "resume")
        response.status = 200
        response.headers.get_content_type.return_value = "text/html"
        response.headers.get_content_charset.return_value = None
        response.read.return_value = b"<title>Loading</title><script>private</script>"
        assert kernel.act(target, "import")["category"] == "failed"
        assert kernel.store.count_l0("web") == 0


def test_messages_reference_includes_wal_and_attributed_text(kernel, tmp_path):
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
    record, = kernel.store.list_l0("imessage")
    assert record.external_uri == path.resolve().as_uri() and not record.blob_relpath
    path.unlink()
    with pytest.raises(IngestionError, match="unavailable"):
        kernel.recompute(force=True)
    # An offline reference must not erase previously indexed messages.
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
    assert kernel.act(pipeline, "sync")["l0_count"] == 1
    assert not list(kernel.store.l0_blobs_dir.iterdir())
    kernel.recompute(force=True)
    hits = kernel.call_tool("search", query="outlook", source="apple-mail")
    item = kernel.call_tool("get", id=hits[0]["id"])
    assert item["time"] == "2025-11-11T16:30:00+00:00"
    assert item["body"] == "Résumé\n\nForecast & outlook"
    assert len(item["thread_context"]) == 2
    assert kernel.call_tool("get", id=item["attachment_refs"][0], include_binary=True)["binary"] == b"abc"
    message.unlink()
    kernel.recompute(force=True)
    assert kernel.store.get_l1(item["id"]) is not None
    with pytest.raises(IngestionError, match="moved or changed"):
        kernel.call_tool("get", id=item["attachment_refs"][0], include_binary=True)


def test_mail_accounts_track_shared_messages_independently(kernel, tmp_path):
    with pytest.raises(IngestionError):
        kernel.start_pipeline("apple-mail", {"account": "Work"})
    ids = []
    for label in ("Work", "Personal"):
        folder = tmp_path / label
        folder.mkdir()
        (folder / "shared.eml").write_bytes(b"Message-ID: <shared@example.org>\n\nShared")
        (folder / "own.eml").write_text(f"Message-ID: <{label}@example.org>\n\n{label}")
        pipe = kernel.start_pipeline("apple-mail", {"account": label, "path": str(folder)})
        assert pipe["title"] == label
        ids.append(pipe["pipeline_id"])
        assert kernel.act(ids[-1], "import")["data"]["stats"]["added"] == 2
        assert kernel.act(ids[-1], "sync")["data"]["stats"]["added"] == 0

    assert kernel.store.count_l1("apple-mail") == 3
    for pipe in kernel.list_pipelines("apple-mail", include_connections=True):
        assert pipe["connections"][0]["flow"]["l1_by_type"] == {"Message": 2}
    changed = kernel.act(ids[0], "sync", {"path": str(tmp_path / "Personal")})
    assert changed["category"] == "failed"
    assert changed["data"]["path"] == str(tmp_path / "Work")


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
        url = "https://example.org/news.xml"
        assert kernel.act("rss", "import", {"url": url})["category"] == "failed"
        assert kernel.store.count_l0("rss") == 0
        card, = kernel.list_pipelines("rss", include_connections=True)[0]["connections"]
        assert [s["label"] for s in card["steps"] if s["status"] == "failed"] == ["Check entries"]
        assert kernel.act("rss", "resume")["state"] == "ready"
        assert kernel.act("rss", "import")["category"] == "idle"
        assert fetch.call_args.args[0].full_url == url
        assert kernel.act("rss", "sync")["l0_count"] == 1
        assert kernel.act("rss", "sync")["l0_count"] == 2
    assert kernel.store.count_l1("rss") == 1
    assert kernel.list_pipelines("rss", include_connections=True)[0]["connections"][0]["flow"]["count"] == 2
    item = kernel.call_tool("get", id=kernel.call_tool("search", query="revised")[0]["id"])
    assert item["structure"]["url"] == "https://example.org/1"
    assert item["text"] == "Revised"
    assert len(item["provenance_refs"]) == 2


def test_independent_feed_connections_and_shared_xml(kernel):
    raw = b"<rss><channel><item><guid>1</guid><title>Alert</title></item></channel></rss>"
    urls = ["https://example.org/weather", "https://example.org/releases"]
    with patch("beaverlife.extensions.rss.urlopen") as fetch:
        first = kernel.start_pipeline("rss")["pipeline_id"]
        assert kernel.act(first, "import")["category"] == "failed"
        fetch.assert_not_called()
        kernel.act(first, "resume")
        fetch.side_effect = lambda *args, **kwargs: BytesIO(raw)
        assert kernel.act(first, "import", {"url": urls[0]})["category"] == "idle"
        second = kernel.start_pipeline("rss", {"url": urls[1]})["pipeline_id"]
        assert kernel.act(second, "import")["category"] == "idle"
        assert kernel.status(first)["title"] != kernel.status(second)["title"]
        for pipe in kernel.list_pipelines("rss", include_connections=True):
            flow = pipe["connections"][0]["flow"]
            assert flow["count"] == 1
            assert flow["l1_by_type"] == {"Document": 1}
        assert kernel.act(first, "sync")["l0_count"] == 1
        assert kernel.act(second, "sync")["l0_count"] == 1
        assert [c.args[0].full_url for c in fetch.call_args_list] == urls * 2
        assert kernel.act(first, "sync", {"url": urls[1]})["category"] == "failed"
        assert kernel.status(first)["data"]["url"] == urls[0]
    archives = kernel.store.list_l0("rss")
    assert len(archives) == 2
    assert archives[0].blob_relpath == archives[1].blob_relpath
    kernel.recompute(force=True)
    hits = kernel.call_tool("search", source="rss", query="Alert")
    assert len(hits) == 2
    assert {kernel.call_tool("get", id=h["id"])["metadata"]["feed"] for h in hits} == set(urls)


def test_bind_preexisting_unscoped_feed_without_reimport(kernel):
    url = "https://example.org/updates"
    raw = b"<rss><channel><item><guid>1</guid><title>Release</title></item></channel></rss>"
    previous, _ = kernel.store.put_l0_bytes("rss", raw, metadata={"url": url})
    target = kernel.start_pipeline("rss")["pipeline_id"]
    row = kernel.store.get_pipeline(target)
    row.l0_refs = [previous.ref]
    row.state, row.category, row.data = "done", "idle", {"stats": {"entries": 1}}
    kernel.store.save_pipeline(row)
    with patch("beaverlife.extensions.rss.urlopen", return_value=BytesIO(raw)):
        result = kernel.act(target, "sync", {"url": url})
    assert result["category"] == "idle"
    assert result["data"]["url"] == url
    assert result["l0_refs"] == [previous.ref]
    assert kernel.store.count_l0("rss") == 1
