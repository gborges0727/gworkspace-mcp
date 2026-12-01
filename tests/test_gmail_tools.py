import base64
import email
from email import policy
from unittest import mock

import anyio
import pytest
from mcp.server.mcpserver import Context as MCPContext
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

from conftest import FAKE_TOKEN, add
from gworkspace_mcp import context
from gworkspace_mcp.config import READ_ONLY_SCOPES, READ_WRITE_SCOPES, Account
from gworkspace_mcp.server import create_server
from gworkspace_mcp.tools import drive_content as dc

ME = "me@llc.com"


def call(mcp, name, args):
    return anyio.run(mcp._tool_manager.call_tool, name, args, MCPContext(mcp_server=mcp))


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode_raw(raw: str):
    return email.message_from_bytes(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)),
                                    policy=policy.default)


def add_account(store, label, email_addr, read_only=False, no_send=False, services=None):
    """Like conftest.add, but with no_send and services."""
    token = {**FAKE_TOKEN, "scopes": READ_ONLY_SCOPES if read_only else READ_WRITE_SCOPES}
    account = Account(label, email_addr, read_only, token, services=services, no_send=no_send)
    store.save(account)
    return account


class Req:
    """A fake googleapiclient request: execute() returns resp (or raises it)."""

    def __init__(self, resp, log=None):
        self.resp, self.log = resp, log

    def execute(self):
        if self.log is not None:
            self.log.append(self)
        if isinstance(self.resp, Exception):
            raise self.resp
        return self.resp


class FakeBatch:
    def __init__(self, owner, callback):
        self.owner, self.callback, self.items = owner, callback, []

    def add(self, request, request_id=None):
        self.items.append((request_id, request))

    def execute(self):
        self.owner.batches.append([rid for rid, _ in self.items])
        for rid, req in self.items:
            self.callback(rid, req.resp, None)


class Google:
    def __init__(self):
        self.gmail = mock.MagicMock(name="gmail")
        self.batches: list[list[str]] = []
        self.gmail.new_batch_http_request.side_effect = lambda callback: FakeBatch(self, callback)
        self.built: list[str] = []
        u = self.gmail.users.return_value
        self.users = u
        self.messages = u.messages.return_value
        self.threads = u.threads.return_value
        self.drafts = u.drafts.return_value
        self.labels = u.labels.return_value
        self.attachments = self.messages.attachments.return_value
        self.send_as = u.settings.return_value.sendAs.return_value
        self.send_as.list.return_value.execute.return_value = {"sendAs": [
            {"sendAsEmail": ME, "displayName": "Me", "isPrimary": True, "isDefault": True,
             "signature": "<b>Gabe</b>"},
            {"sendAsEmail": "alias@llc.com", "displayName": "Alias", "signature": ""},
        ]}

    def __call__(self, api, version, credentials=None, cache_discovery=False):
        self.built.append(api)
        return self.gmail


@pytest.fixture
def g(store):
    add(store, "llc", ME)
    google = Google()
    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build", side_effect=google):
        google.mcp = create_server(store)
        google.store = store
        yield google


def headers(**kw):
    names = {"message_id": "Message-ID", "reply_to": "Reply-To"}
    return [{"name": names.get(k, k.capitalize()), "value": v} for k, v in kw.items()]


def original(text=b"original text", html=None, attachments=(), **hdrs):
    hdrs = {"From": "Alice <alice@x.com>", "To": f"{ME}, Bob <bob@x.com>", "Cc": "carol@x.com",
            "Subject": "Plans", "Date": "Mon, 1 Dec 2026 10:00:00 +0000",
            "Message-ID": "<orig@x.com>", "References": "<root@x.com>", **hdrs}
    parts = [{"mimeType": "text/plain", "filename": "", "headers": [], "body": {"data": b64url(text)}}]
    if html:
        parts.append({"mimeType": "text/html", "filename": "", "headers": [], "body": {"data": b64url(html)}})
    body = {"mimeType": "multipart/alternative", "filename": "", "headers": [], "body": {}, "parts": parts}
    top = [body] + [{"partId": str(i + 1), "mimeType": mime, "filename": name, "headers": [],
                     "body": {"attachmentId": aid, "size": size}}
                    for i, (aid, name, mime, size) in enumerate(attachments)]
    return {"id": "m1", "threadId": "t1", "labelIds": ["INBOX"], "snippet": "snip",
            "payload": {"mimeType": "multipart/mixed", "filename": "",
                        "headers": [{"name": k, "value": v} for k, v in hdrs.items()],
                        "body": {}, "parts": top}}


def sent_raw(g, method="send"):
    if method == "send":
        return g.messages.send.call_args.kwargs["body"]
    return g.drafts.create.call_args.kwargs["body"]["message"]


# ---- search -------------------------------------------------------------------------

def thread(tid, n):
    return {"id": tid, "messages": [{"id": f"{tid}-m{i}", "snippet": f"s{i}", "labelIds": ["INBOX"],
                                     "payload": {"headers": [{"name": "From", "value": f"p{i}@x.com"},
                                                             {"name": "Subject", "value": "Hi"}]}}
                                    for i in range(n)]}


def setup_threads(g, counts):
    g.threads.list.return_value.execute.return_value = {
        "threads": [{"id": f"t{i}"} for i in range(len(counts))], "nextPageToken": "NEXT",
        "resultSizeEstimate": 99}
    g.threads.get.side_effect = lambda **kw: Req(thread(kw["id"], counts[int(kw["id"][1:])]))


def test_search_threads_minimal_batches_one_round_trip(g):
    setup_threads(g, [7] * 20)
    out = call(g.mcp, "gmail_search", {"query": "from:alice", "page_size": 500})
    kwargs = g.threads.list.call_args.kwargs
    assert kwargs["q"] == "from:alice" and kwargs["maxResults"] == 50 and kwargs["includeSpamTrash"] is False
    assert len(g.batches) == 1 and len(g.batches[0]) == 20
    get_kw = g.threads.get.call_args.kwargs
    assert get_kw["format"] == "metadata" and get_kw["metadataHeaders"] == ["From", "To", "Cc", "Subject", "Date"]
    first = out["threads"][0]
    assert first["messageCount"] == 7 and len(first["messages"]) == 5
    assert first["messages"][-1]["id"] == "t0-m6"
    assert first["viewUrl"] == f"https://mail.google.com/mail/u/{ME}/#all/t0"
    assert first["messages"][0] == {"id": "t0-m2", "from": "p2@x.com", "subject": "Hi", "snippet": "s2",
                                    "labelIds": ["INBOX"]}
    assert out["nextPageToken"] == "NEXT"


def test_search_threads_summary_and_ids(g):
    setup_threads(g, [3, 1])
    out = call(g.mcp, "gmail_search", {"view": "summary", "include_trash": True})
    assert [len(t["messages"]) for t in out["threads"]] == [1, 1]
    assert out["threads"][0]["messages"][0]["id"] == "t0-m2"
    assert g.threads.list.call_args.kwargs["includeSpamTrash"] is True
    g.batches.clear()
    out = call(g.mcp, "gmail_search", {"view": "ids"})
    assert out["threadIds"] == ["t0", "t1"] and g.batches == []
    with pytest.raises(ToolError, match="Unknown view"):
        call(g.mcp, "gmail_search", {"view": "everything"})


# ---- reading ------------------------------------------------------------------------

def test_get_thread_skips_drafts(g):
    m = original()
    draft = {**original(), "id": "d1", "labelIds": ["DRAFT"]}
    g.threads.get.return_value.execute.return_value = {"id": "t1", "messages": [m, draft]}
    out = call(g.mcp, "gmail_get_thread", {"thread_id": "t1"})
    assert g.threads.get.call_args.kwargs["format"] == "full"
    assert out["messageCount"] == 1 and out["messages"][0]["body"] == "original text"


def test_get_message_metadata_uses_metadata_format(g):
    g.messages.get.return_value.execute.return_value = original()
    out = call(g.mcp, "gmail_get_message", {"message_id": "m1", "message_format": "metadata"})
    assert g.messages.get.call_args.kwargs["format"] == "metadata"
    assert out["from"] == "Alice <alice@x.com>" and "body" not in out


def test_list_labels_batches_counts(g):
    g.labels.list.return_value.execute.return_value = {"labels": [
        {"id": "INBOX", "name": "INBOX", "type": "system"}, {"id": "Label_1", "name": "Work", "type": "user"}]}
    g.labels.get.side_effect = lambda **kw: Req({"id": kw["id"], "name": kw["id"], "type": "user",
                                                 "messagesTotal": 4, "messagesUnread": 1,
                                                 "color": {"backgroundColor": "#000000"}})
    out = call(g.mcp, "gmail_list_labels", {})
    assert len(g.batches) == 1 and g.batches[0] == ["INBOX", "Label_1"]
    assert out["labels"][1]["messagesTotal"] == 4 and out["labels"][1]["color"]


def setup_attachment(g, name, mime, data, aid="A1"):
    g.messages.get.return_value.execute.return_value = original(attachments=[(aid, name, mime, len(data))])
    g.attachments.get.return_value.execute.return_value = {"data": b64url(data), "size": len(data)}


def test_read_attachment_save_to_folder(g, tmp_path):
    setup_attachment(g, "report.pdf", "application/pdf", b"%PDF bytes")
    out = call(g.mcp, "gmail_read_attachment", {"message_id": "m1", "filename": "REPORT.pdf", "save_to": str(tmp_path)})
    assert out["path"] == str(tmp_path / "report.pdf") and out["bytes"] == 10
    assert (tmp_path / "report.pdf").read_bytes() == b"%PDF bytes"
    assert g.attachments.get.call_args.kwargs == {"userId": "me", "messageId": "m1", "id": "A1"}


def test_read_attachment_text_extraction(g, monkeypatch):
    setup_attachment(g, "report.pdf", "application/pdf", b"%PDF bytes")
    monkeypatch.setattr(dc, "pdf_text", lambda data: "--- Page 1 ---\nhello")
    out = call(g.mcp, "gmail_read_attachment", {"message_id": "m1", "attachment_id": "A1"})
    assert out["text"] == "--- Page 1 ---\nhello" and out["truncated"] is False


def test_read_attachment_plain_text_and_image(g):
    setup_attachment(g, "notes.txt", "text/plain", b"note body")
    assert call(g.mcp, "gmail_read_attachment", {"message_id": "m1", "attachment_id": "A1"})["text"] == "note body"
    setup_attachment(g, "pic.png", "image/png", b"\x89PNG")
    assert isinstance(call(g.mcp, "gmail_read_attachment", {"message_id": "m1", "attachment_id": "1"}), Image)


def test_read_attachment_unsupported_and_no_match(g):
    setup_attachment(g, "a.zip", "application/zip", b"PK")
    with pytest.raises(ToolError, match="save_to"):
        call(g.mcp, "gmail_read_attachment", {"message_id": "m1", "attachment_id": "A1"})
    out = call(g.mcp, "gmail_read_attachment", {"message_id": "m1", "filename": "nope.pdf"})
    assert out["attachments"][0]["filename"] == "a.zip"


def test_read_attachment_refuses_over_25mb(g):
    g.messages.get.return_value.execute.return_value = original(
        attachments=[("A1", "huge.bin", "application/octet-stream", 26 * 1024 * 1024)])
    with pytest.raises(ToolError, match="25 MB"):
        call(g.mcp, "gmail_read_attachment", {"message_id": "m1", "attachment_id": "A1"})
    g.attachments.get.assert_not_called()


# ---- drafts and send ----------------------------------------------------------------

def test_create_draft_builds_message(g, tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("attached")
    g.drafts.create.return_value.execute.return_value = {"id": "d1", "message": {"id": "m9", "threadId": "t9"}}
    out = call(g.mcp, "gmail_create_draft", {"to": ["bob@x.com"], "subject": "Hi", "body": "Hello",
                                       "attachments": [{"path": str(f)}]})
    assert out["draftId"] == "d1" and out["sent"] is False
    msg = decode_raw(sent_raw(g, "draft")["raw"])
    assert msg["To"] == "bob@x.com" and msg["Subject"] == "Hi"
    assert [p.get_filename() for p in msg.iter_attachments()] == ["a.txt"]
    g.send_as.list.assert_not_called()


def test_create_draft_from_address_and_signature(g):
    g.drafts.create.return_value.execute.return_value = {"id": "d1", "message": {"id": "m9"}}
    call(g.mcp, "gmail_create_draft", {"to": ["bob@x.com"], "body": "Hello", "from_address": "alias@llc.com"})
    assert decode_raw(sent_raw(g, "draft")["raw"])["From"] == "Alias <alias@llc.com>"
    call(g.mcp, "gmail_create_draft", {"to": ["bob@x.com"], "body": "Hello", "include_signature": True})
    assert "Gabe" in decode_raw(sent_raw(g, "draft")["raw"]).get_content()
    with pytest.raises(ToolError, match="alias@llc.com"):
        call(g.mcp, "gmail_create_draft", {"to": ["bob@x.com"], "body": "x", "from_address": "other@x.com"})


def test_update_draft_keeps_thread(g):
    g.drafts.get.return_value.execute.return_value = {"id": "d1", "message": {
        "id": "m9", "threadId": "t1", "payload": {"headers": headers(**{"In-Reply-To": "<orig@x.com>"})}}}
    g.drafts.update.return_value.execute.return_value = {"id": "d1", "message": {"id": "m10", "threadId": "t1"}}
    call(g.mcp, "gmail_update_draft", {"draft_id": "d1", "to": ["bob@x.com"], "body": "new"})
    body = g.drafts.update.call_args.kwargs["body"]
    assert body["id"] == "d1" and body["message"]["threadId"] == "t1"
    assert decode_raw(body["message"]["raw"])["In-Reply-To"] == "<orig@x.com>"


def test_send_message_and_draft_id_rules(g):
    g.messages.send.return_value.execute.return_value = {"id": "s1", "threadId": "t5", "labelIds": ["SENT"]}
    out = call(g.mcp, "gmail_send", {"to": ["bob@x.com"], "subject": "Hi", "body": "Hello"})
    assert out == {"id": "s1", "threadId": "t5", "labelIds": ["SENT"], "sent": True,
                   "viewUrl": f"https://mail.google.com/mail/u/{ME}/#all/t5"}
    g.drafts.send.return_value.execute.return_value = {"id": "s2", "threadId": "t6"}
    call(g.mcp, "gmail_send", {"draft_id": "d1"})
    assert g.drafts.send.call_args.kwargs["body"] == {"id": "d1"}
    with pytest.raises(ToolError, match="not both"):
        call(g.mcp, "gmail_send", {"draft_id": "d1", "body": "x"})
    with pytest.raises(ToolError, match="recipient"):
        call(g.mcp, "gmail_send", {"body": "x"})


# ---- reply and forward --------------------------------------------------------------

def test_reply_all_headers_and_quote(g):
    g.messages.get.return_value.execute.return_value = original()
    g.messages.send.return_value.execute.return_value = {"id": "r1", "threadId": "t1"}
    call(g.mcp, "gmail_reply", {"message_id": "m1", "body": "Sounds good", "reply_all": True})
    body = sent_raw(g)
    assert body["threadId"] == "t1"
    msg = decode_raw(body["raw"])
    assert msg["To"] == "Alice <alice@x.com>, Bob <bob@x.com>"
    assert msg["Cc"] == "carol@x.com"
    assert msg["Subject"] == "Re: Plans"
    assert msg["In-Reply-To"] == "<orig@x.com>"
    assert msg["References"] == "<root@x.com> <orig@x.com>"
    text = msg.get_content()
    assert text.startswith("Sounds good")
    assert "On Mon, 1 Dec 2026 10:00:00 +0000, Alice <alice@x.com> wrote:\n> original text" in text


def test_reply_html_quote_and_from_alias(g):
    g.messages.get.return_value.execute.return_value = original(
        To="alias@llc.com", Subject="RE: Plans", html=b"<p>orig html</p>")
    g.messages.send.return_value.execute.return_value = {"id": "r1", "threadId": "t1"}
    call(g.mcp, "gmail_reply", {"message_id": "m1", "html_body": "<p>Yes</p>"})
    msg = decode_raw(sent_raw(g)["raw"])
    assert msg["Subject"] == "RE: Plans" and msg["To"] == "Alice <alice@x.com>"
    assert msg["From"] == "Alias <alias@llc.com>"
    html = msg.get_payload()[1].get_content()
    assert "<blockquote" in html and "<p>orig html</p>" in html


def test_forward_header_block_and_reattach(g):
    g.messages.get.return_value.execute.return_value = original(
        attachments=[("A1", "a.pdf", "application/pdf", 4)])
    g.attachments.get.return_value.execute.return_value = {"data": b64url(b"%PDF")}
    g.messages.send.return_value.execute.return_value = {"id": "f1", "threadId": "t7"}
    call(g.mcp, "gmail_forward", {"message_id": "m1", "to": ["dan@x.com"], "forward_text": "FYI"})
    body = sent_raw(g)
    assert "threadId" not in body
    msg = decode_raw(body["raw"])
    assert msg["Subject"] == "Fwd: Plans" and msg["To"] == "dan@x.com"
    text = msg.get_body(preferencelist=("plain",)).get_content()
    assert text.startswith("FYI")
    assert ("---------- Forwarded message ---------\nFrom: Alice <alice@x.com>\n"
            "Date: Mon, 1 Dec 2026 10:00:00 +0000\nSubject: Plans\nTo: me@llc.com, Bob <bob@x.com>") in text
    assert "original text" in text
    [att] = list(msg.iter_attachments())
    assert att.get_filename() == "a.pdf" and att.get_content() == b"%PDF"


def test_forward_enforces_25mb_before_fetching(g):
    g.messages.get.return_value.execute.return_value = original(
        attachments=[("A1", "big.bin", "application/octet-stream", 26 * 1024 * 1024)])
    with pytest.raises(ToolError, match="25 MB"):
        call(g.mcp, "gmail_forward", {"message_id": "m1", "to": ["dan@x.com"]})
    g.attachments.get.assert_not_called()


# ---- labels ------------------------------------------------------------------------

def test_update_labels_maps_names_to_ids(g):
    g.labels.list.return_value.execute.return_value = {"labels": [
        {"id": "INBOX", "name": "INBOX", "type": "system"}, {"id": "Label_7", "name": "Client Work", "type": "user"}]}
    g.messages.modify.return_value.execute.return_value = {"id": "m1", "threadId": "t1", "labelIds": ["Label_7"]}
    out = call(g.mcp, "gmail_update_labels", {"message_id": "m1", "add_label_ids": ["client work", "starred"],
                                        "remove_label_ids": ["inbox", "CATEGORY_promotions"]})
    assert g.messages.modify.call_args.kwargs["body"] == {"addLabelIds": ["Label_7", "STARRED"],
                                                         "removeLabelIds": ["INBOX", "CATEGORY_PROMOTIONS"]}
    assert out["labelIds"] == ["Label_7"]
    with pytest.raises(ToolError, match="No label"):
        call(g.mcp, "gmail_update_labels", {"message_id": "m1", "add_label_ids": ["Nope"]})


def test_system_labels_skip_listing(g):
    g.threads.modify.return_value.execute.return_value = {"id": "t1", "messages": [{"labelIds": ["INBOX"]}]}
    call(g.mcp, "gmail_update_labels", {"thread_id": "t1", "remove_label_ids": ["UNREAD"]})
    g.labels.list.assert_not_called()


@pytest.mark.parametrize("tool,args", [
    ("gmail_update_labels", {"add_label_ids": ["STARRED"]}),
    ("gmail_update_labels", {"add_label_ids": ["STARRED"], "message_id": "m1", "thread_id": "t1"}),
    ("gmail_trash", {}), ("gmail_trash", {"message_id": "m1", "thread_id": "t1"}),
    ("gmail_mark_spam", {}),
])
def test_exactly_one_of_message_or_thread(g, tool, args):
    with pytest.raises(ToolError, match="exactly one"):
        call(g.mcp, tool, args)


def test_trash_restore_and_spam(g):
    g.threads.untrash.return_value.execute.return_value = {"id": "t1", "messages": []}
    out = call(g.mcp, "gmail_trash", {"thread_id": "t1", "restore": True})
    assert out["trashed"] is False and g.threads.untrash.called and not g.threads.trash.called
    g.messages.modify.return_value.execute.return_value = {"id": "m1", "threadId": "t1"}
    call(g.mcp, "gmail_mark_spam", {"message_id": "m1"})
    assert g.messages.modify.call_args.kwargs["body"] == {"addLabelIds": ["SPAM"], "removeLabelIds": ["INBOX"]}
    call(g.mcp, "gmail_mark_spam", {"message_id": "m1", "not_spam": True})
    assert g.messages.modify.call_args.kwargs["body"] == {"addLabelIds": ["INBOX"], "removeLabelIds": ["SPAM"]}


def test_label_crud(g):
    g.labels.list.return_value.execute.return_value = {"labels": [
        {"id": "INBOX", "name": "INBOX", "type": "system"},
        {"id": "Label_7", "name": "Work", "type": "user", "color": {"backgroundColor": "#000000", "textColor": "#ffffff"}}]}
    g.labels.create.return_value.execute.return_value = {"id": "Label_8", "name": "New", "type": "user"}
    call(g.mcp, "gmail_create_label", {"name": "New", "show_in_label_list": False})
    assert g.labels.create.call_args.kwargs["body"] == {"name": "New", "labelListVisibility": "labelHide",
                                                        "messageListVisibility": "show"}
    with pytest.raises(ToolError, match="both"):
        call(g.mcp, "gmail_create_label", {"name": "New", "text_color": "#000000"})
    g.labels.patch.return_value.execute.return_value = {"id": "Label_7", "name": "Job"}
    call(g.mcp, "gmail_update_label", {"label": "work", "new_name": "Job", "background_color": "#fb4c2f"})
    assert g.labels.patch.call_args.kwargs["body"] == {
        "name": "Job", "color": {"backgroundColor": "#fb4c2f", "textColor": "#ffffff"}}
    call(g.mcp, "gmail_delete_label", {"label": "Work"})
    assert g.labels.delete.call_args.kwargs == {"userId": "me", "id": "Label_7"}
    with pytest.raises(ToolError, match="system label"):
        call(g.mcp, "gmail_delete_label", {"label": "inbox"})


# ---- send rules --------------------------------------------------------------------

@pytest.fixture
def nosend(store):
    add_account(store, "ns", "ns@x.com", no_send=True)
    add_account(store, "ro", "ro@x.com", read_only=True)
    google = Google()
    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build", side_effect=google):
        google.mcp = create_server(store)
        yield google


def test_send_message_refuses_no_send_without_build(nosend):
    with pytest.raises(ToolError, match="no-send"):
        call(nosend.mcp, "gmail_send", {"to": ["bob@x.com"], "body": "x", "account": "ns"})
    assert nosend.built == []


@pytest.mark.parametrize("tool,args", [
    ("gmail_reply", {"message_id": "m1", "body": "x"}),
    ("gmail_forward", {"message_id": "m1", "to": ["dan@x.com"]}),
])
def test_reply_and_forward_respect_no_send(nosend, tool, args):
    with pytest.raises(ToolError, match="no-send"):
        call(nosend.mcp, tool, {**args, "account": "ns"})
    assert nosend.built == []
    nosend.messages.get.return_value.execute.return_value = original()
    nosend.drafts.create.return_value.execute.return_value = {"id": "d1", "message": {"id": "m2", "threadId": "t1"}}
    out = call(nosend.mcp, tool, {**args, "account": "ns", "as_draft": True})
    assert out["draftId"] == "d1" and out["sent"] is False and "not sent" in out["note"]
    nosend.messages.send.assert_not_called()
    if tool == "gmail_reply":
        assert nosend.drafts.create.call_args.kwargs["body"]["message"]["threadId"] == "t1"


WRITE_CALLS = [
    ("gmail_create_draft", {"to": ["a@x.com"], "body": "x"}),
    ("gmail_update_draft", {"draft_id": "d1", "body": "x"}),
    ("gmail_delete_draft", {"draft_id": "d1"}),
    ("gmail_send", {"to": ["a@x.com"], "body": "x"}),
    ("gmail_reply", {"message_id": "m1", "body": "x", "as_draft": True}),
    ("gmail_reply", {"message_id": "m1", "body": "x"}),
    ("gmail_forward", {"message_id": "m1", "to": ["a@x.com"], "as_draft": True}),
    ("gmail_update_labels", {"message_id": "m1", "add_label_ids": ["STARRED"]}),
    ("gmail_trash", {"message_id": "m1"}),
    ("gmail_mark_spam", {"message_id": "m1"}),
    ("gmail_create_label", {"name": "x"}),
    ("gmail_update_label", {"label": "x", "new_name": "y"}),
    ("gmail_delete_label", {"label": "x"}),
]


@pytest.mark.parametrize("tool,args", WRITE_CALLS)
def test_read_only_refuses_every_write(nosend, tool, args):
    with pytest.raises(ToolError, match="read-only"):
        call(nosend.mcp, tool, {**args, "account": "ro"})
    assert nosend.built == []


def test_write_and_send_registration(g):
    ctx_tools = {t.name for t in g.mcp._tool_manager.list_tools()}
    gmail_tools = {"gmail_search", "gmail_get_thread", "gmail_get_message", "gmail_list_drafts", "gmail_get_draft", "gmail_list_labels",
                   "gmail_read_attachment", "gmail_create_draft", "gmail_update_draft", "gmail_delete_draft", "gmail_send", "gmail_reply",
                   "gmail_forward", "gmail_update_labels", "gmail_trash", "gmail_mark_spam", "gmail_create_label", "gmail_update_label",
                   "gmail_delete_label"}
    assert gmail_tools <= ctx_tools
    assert {w for w, _ in WRITE_CALLS} == gmail_tools - {"gmail_search", "gmail_get_thread", "gmail_get_message",
                                                         "gmail_list_drafts", "gmail_get_draft", "gmail_list_labels",
                                                         "gmail_read_attachment"}


def test_list_and_get_drafts(g):
    g.drafts.list.return_value.execute.return_value = {"drafts": [{"id": "d1"}, {"id": "d2"}]}
    g.drafts.get.side_effect = lambda **kw: Req({"id": kw["id"], "message": {**original(), "id": "m-" + kw["id"]}})
    out = call(g.mcp, "gmail_list_drafts", {"query": "to:bob"})
    assert len(g.batches) == 1 and g.drafts.list.call_args.kwargs["q"] == "to:bob"
    assert [d["draftId"] for d in out["drafts"]] == ["d1", "d2"]
    assert out["drafts"][0]["subject"] == "Plans" and "body" not in out["drafts"][0]
    one = call(g.mcp, "gmail_get_draft", {"draft_id": "d1"})
    assert one["draftId"] == "d1" and one["body"] == "original text" and "htmlBody" in one
