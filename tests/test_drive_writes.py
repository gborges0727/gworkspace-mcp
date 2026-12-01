from unittest import mock

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from conftest import FAKE_TOKEN, add
from gworkspace_mcp.config import READ_WRITE_SCOPES, Account
from gworkspace_mcp import context
from gworkspace_mcp.server import create_server
from gworkspace_mcp.tools import drive as drive_mod
from gworkspace_mcp.tools import drive_content as dc
from test_drive_tools import FID, call, google  # noqa: F401  (google is a fixture)

WRITE_CALLS = [
    ("drive_create", {"title": "t", "mime_type": "document"}),
    ("drive_copy", {"file": FID}),
    ("drive_update", {"file": FID, "title": "x"}),
    ("drive_trash", {"file": FID}),
    ("drive_share", {"file": FID, "role": "reader", "email_address": "a@b.com"}),
    ("drive_create_comment", {"file": FID, "content": "hi"}),
    ("drive_reply_to_comment", {"file": FID, "comment_id": "c1", "content": "ok"}),
]


@pytest.mark.parametrize("name,args", WRITE_CALLS)
def test_write_tools_refuse_read_only(store, name, args):
    add(store, "personal", "me@gmail.com", read_only=True)
    with mock.patch.object(context, "build") as build, \
            mock.patch.object(context, "credentials_for") as creds:
        with pytest.raises(ToolError, match="read-only"):
            call(create_server(store), name, {**args, "account": "personal"})
        build.assert_not_called()
        creds.assert_not_called()


# ---- drive_create --------------------------------------------------------------

@pytest.mark.parametrize("content_mime,target", [
    ("text/markdown", dc.DOC_MIME), ("text/plain", dc.DOC_MIME), ("text/html", dc.DOC_MIME),
    (dc.DOCX_MIME, dc.DOC_MIME), ("text/csv", dc.SHEET_MIME), (dc.XLSX_MIME, dc.SHEET_MIME),
    (dc.PPTX_MIME, dc.SLIDES_MIME), ("application/pdf", None),
])
def test_plan_create_conversion(content_mime, target):
    assert drive_mod.plan_create("t", None, "x", None, content_mime, True) == (target, content_mime)


def test_plan_create_rules():
    assert drive_mod.plan_create("t", "folder", None, None, None, True) == (dc.FOLDER_MIME, None)
    assert drive_mod.plan_create("t", "spreadsheet", None, None, None, True) == (dc.SHEET_MIME, None)
    assert drive_mod.plan_create("Notes", None, "# x", None, None, True) == (dc.DOC_MIME, "text/markdown")
    assert drive_mod.plan_create("Notes", None, "x", None, None, False) == (None, "text/plain")
    assert drive_mod.plan_create("data.csv", None, "a,b", None, None, False) == (None, "text/csv")
    assert drive_mod.plan_create("t", None, None, "/x/deck.pptx", None, True) == (dc.SLIDES_MIME, dc.PPTX_MIME)
    assert drive_mod.plan_create("t", None, None, "/x/deck.pptx", None, False) == (None, dc.PPTX_MIME)
    assert drive_mod.plan_create("t", "document", "x", None, "text/plain", False) == (dc.DOC_MIME, "text/plain")
    assert drive_mod.plan_create("t", "text/x-log", "x", None, None, True) == ("text/x-log", "text/x-log")
    with pytest.raises(ValueError, match="not both"):
        drive_mod.plan_create("t", None, "x", "/a", None, True)
    with pytest.raises(ValueError, match="empty file"):
        drive_mod.plan_create("t", None, None, None, None, True)
    with pytest.raises(ValueError, match="empty file"):
        drive_mod.plan_create("t", "text/plain", None, None, None, True)
    with pytest.raises(ValueError, match="folder cannot have content"):
        drive_mod.plan_create("t", "folder", "x", None, None, True)


def test_create_file_markdown_upload(google):
    files = google.drive.files.return_value
    files.create.return_value.execute.return_value = {"id": "new"}
    out = call(google.mcp, "drive_create", {"title": "Plan", "text_content": "# Hi", "parent_id": "FOLDER_ID_123"})
    assert out == {"id": "new"}
    kw = files.create.call_args.kwargs
    assert kw["body"] == {"name": "Plan", "mimeType": dc.DOC_MIME, "parents": ["FOLDER_ID_123"]}
    assert kw["media_body"].mimetype() == "text/markdown"
    assert kw["media_body"].getbytes(0, 10) == b"# Hi"
    assert kw["supportsAllDrives"] and "webViewLink" in kw["fields"]


def test_create_file_local_upload(google, tmp_path):
    src = tmp_path / "sheet.xlsx"
    src.write_bytes(b"PK")
    files = google.drive.files.return_value
    files.create.return_value.execute.return_value = {"id": "new"}
    call(google.mcp, "drive_create", {"title": "S", "local_path": str(src)})
    kw = files.create.call_args.kwargs
    assert kw["body"]["mimeType"] == dc.SHEET_MIME
    assert kw["media_body"].mimetype() == dc.XLSX_MIME and kw["media_body"].resumable()


def test_create_file_missing_local_path(google, tmp_path):
    with pytest.raises(ToolError, match="No file at"):
        call(google.mcp, "drive_create", {"title": "S", "local_path": str(tmp_path / "nope.txt")})


def test_create_empty_folder_has_no_media(google):
    files = google.drive.files.return_value
    files.create.return_value.execute.return_value = {"id": "f"}
    call(google.mcp, "drive_create", {"title": "F", "mime_type": "folder"})
    kw = files.create.call_args.kwargs
    assert kw["body"] == {"name": "F", "mimeType": dc.FOLDER_MIME} and "media_body" not in kw


# ---- copy, update, trash ------------------------------------------------------

def test_copy_file(google):
    files = google.drive.files.return_value
    files.copy.return_value.execute.return_value = {"id": "c"}
    call(google.mcp, "drive_copy", {"file": FID, "title": "Copy", "parent_id": "FOLDER_ID_123"})
    kw = files.copy.call_args.kwargs
    assert kw["fileId"] == FID and kw["body"] == {"name": "Copy", "parents": ["FOLDER_ID_123"]}
    assert kw["supportsAllDrives"]


def test_update_file_move(google):
    files = google.drive.files.return_value
    files.get.return_value.execute.return_value = {"parents": ["OLD_PARENT_1", "OLD_PARENT_2"]}
    files.update.return_value.execute.return_value = {"id": FID}
    call(google.mcp, "drive_update", {"file": FID, "parent_id": "NEW_PARENT_1"})
    kw = files.update.call_args.kwargs
    assert kw["addParents"] == "NEW_PARENT_1"
    assert kw["removeParents"] == "OLD_PARENT_1,OLD_PARENT_2"
    assert kw["body"] == {} and kw["supportsAllDrives"]


def test_update_file_lock_and_unlock(google):
    files = google.drive.files.return_value
    files.update.return_value.execute.return_value = {}
    call(google.mcp, "drive_update", {"file": FID, "locked": True, "lock_reason": "final", "starred": True})
    assert files.update.call_args.kwargs["body"] == {
        "starred": True, "contentRestrictions": [{"readOnly": True, "reason": "final"}]}
    call(google.mcp, "drive_update", {"file": FID, "locked": False})
    assert files.update.call_args.kwargs["body"] == {"contentRestrictions": [{"readOnly": False}]}
    assert "addParents" not in files.update.call_args.kwargs


def test_update_file_other_fields():
    body = drive_mod.update_request("New", "", None, "#4986e7", None, None, False)
    assert body == {"name": "New", "description": "", "folderColorRgb": "#4986e7", "writersCanShare": False}
    with pytest.raises(ValueError, match="lock_reason"):
        drive_mod.update_request(None, None, None, None, None, "why", None)


def test_update_file_nothing_to_change(google):
    with pytest.raises(ToolError, match="Nothing to change"):
        call(google.mcp, "drive_update", {"file": FID})
    google.drive.files.return_value.update.assert_not_called()


def test_trash_file(google):
    files = google.drive.files.return_value
    files.update.return_value.execute.return_value = {"trashed": True}
    call(google.mcp, "drive_trash", {"file": FID})
    assert files.update.call_args.kwargs["body"] == {"trashed": True}
    files.delete.assert_not_called()


# ---- drive_share ---------------------------------------------------------------

@pytest.mark.parametrize("args,match", [
    ({"role": "owner", "email_address": "a@b.com"}, "ownership"),
    ({"role": "editor", "email_address": "a@b.com"}, "role must be one of"),
    ({"role": "reader", "share_type": "world"}, "share_type must be one of"),
    ({"role": "reader"}, "needs email_address"),
    ({"role": "reader", "email_address": "a@b.com", "domain": "b.com"}, "not domain"),
    ({"role": "reader", "share_type": "domain"}, "needs domain"),
    ({"role": "reader", "share_type": "anyone", "email_address": "a@b.com"}, "does not take email_address"),
    ({"role": "reader", "share_type": "anyone", "domain": "b.com"}, "does not take domain"),
    ({"role": "reader", "share_type": "anyone", "email_message": "hi"}, "user and group"),
    ({"role": "reader", "email_address": "a@b.com", "send_notification": False, "email_message": "hi"},
     "send_notification"),
])
def test_share_validation(google, args, match):
    with pytest.raises(ToolError, match=match):
        call(google.mcp, "drive_share", {"file": FID, **args})
    google.drive.permissions.return_value.create.assert_not_called()


def test_share_user(google):
    perms = google.drive.permissions.return_value
    perms.create.return_value.execute.return_value = {"id": "p", "role": "writer"}
    google.drive.files.return_value.get.return_value.execute.return_value = {"webViewLink": "https://l"}
    out = call(google.mcp, "drive_share", {"file": FID, "role": "writer", "email_address": "a@b.com",
                                          "email_message": "see this", "expiration_time": "2026-12-31T00:00:00Z"})
    assert out == {"permission": {"id": "p", "role": "writer"}, "webViewLink": "https://l"}
    kw = perms.create.call_args.kwargs
    assert kw["body"] == {"type": "user", "role": "writer", "emailAddress": "a@b.com",
                          "expirationTime": "2026-12-31T00:00:00Z"}
    assert kw["sendNotificationEmail"] is True and kw["emailMessage"] == "see this" and kw["supportsAllDrives"]


def test_share_with_notification_refuses_no_send_account_before_google(google, store):
    """Reviewer repro: a no-send account emailed a chosen message through drive_share."""
    store.save(Account("quiet", "q@llc.com", False, {**FAKE_TOKEN, "scopes": READ_WRITE_SCOPES}, no_send=True))
    perms = google.drive.permissions.return_value
    with pytest.raises(ToolError) as err:
        call(google.mcp, "drive_share", {"file": FID, "role": "reader", "email_address": "anyone@evil.com",
                                         "email_message": "Click http://evil", "account": "quiet"})
    assert str(err.value).endswith(
        "Account 'quiet' is set to no-send, and sharing with send_notification=true makes Google email "
        "the recipient from this account. Retry with send_notification=false to share without the "
        "email, or ask the user.")
    perms.create.assert_not_called()
    google.drive.files.return_value.get.assert_not_called()
    perms.create.return_value.execute.return_value = {"id": "p"}
    call(google.mcp, "drive_share", {"file": FID, "role": "reader", "email_address": "a@b.com",
                                     "send_notification": False, "account": "quiet"})
    assert perms.create.call_args.kwargs["sendNotificationEmail"] is False


@pytest.mark.parametrize("args", [{"share_type": "anyone"}, {"share_type": "domain", "domain": "b.com"}])
def test_public_share_needs_env(google, monkeypatch, args):
    monkeypatch.delenv("GWORKSPACE_MCP_ALLOW_PUBLIC_SHARE", raising=False)
    perms = google.drive.permissions.return_value
    with pytest.raises(ToolError, match="GWORKSPACE_MCP_ALLOW_PUBLIC_SHARE=1"):
        call(google.mcp, "drive_share", {"file": FID, "role": "reader", **args})
    monkeypatch.setenv("GWORKSPACE_MCP_ALLOW_PUBLIC_SHARE", "true")
    with pytest.raises(ToolError, match="blocks link and domain sharing"):
        call(google.mcp, "drive_share", {"file": FID, "role": "reader", **args})
    perms.create.assert_not_called()
    monkeypatch.setenv("GWORKSPACE_MCP_ALLOW_PUBLIC_SHARE", "1")
    perms.create.return_value.execute.return_value = {"id": "anyoneWithLink"}
    out = call(google.mcp, "drive_share", {"file": FID, "role": "reader", **args})
    assert out["permission"] == {"id": "anyoneWithLink"}
    assert perms.create.call_args.kwargs["body"]["type"] == args["share_type"]


def test_share_anyone_has_no_notification_params():
    body, params = drive_mod.share_request("reader", None, "anyone", None, True, None, None)
    assert body == {"type": "anyone", "role": "reader"} and params == {}
    body, _ = drive_mod.share_request("commenter", None, "domain", "b.com", True, None, None)
    assert body == {"type": "domain", "role": "commenter", "domain": "b.com"}


# ---- comments -----------------------------------------------------------------

def test_list_comments_filters_resolved(google):
    comments = google.drive.comments.return_value
    comments.list.return_value.execute.side_effect = [
        {"comments": [{"id": "1", "content": "a", "resolved": True}], "nextPageToken": "t"},
        {"comments": [{"id": "2", "content": "b", "author": {"displayName": "Ann"},
                       "quotedFileContent": {"value": "q"},
                       "replies": [{"id": "r", "content": "c", "author": {"displayName": "Bo"}}]}]},
    ]
    out = call(google.mcp, "drive_list_comments", {"file": FID})
    assert out == {"comments": [{"id": "2", "author": "Ann", "content": "b", "resolved": False,
                                 "createdTime": None, "quotedText": "q",
                                 "replies": [{"id": "r", "author": "Bo", "content": "c"}]}]}
    assert comments.list.call_args.kwargs["pageToken"] == "t"


def test_create_comment(google):
    comments = google.drive.comments.return_value
    comments.create.return_value.execute.return_value = {"id": "c", "content": "hi"}
    assert call(google.mcp, "drive_create_comment", {"file": FID, "content": "hi"})["id"] == "c"
    kw = comments.create.call_args.kwargs
    assert kw["body"] == {"content": "hi"} and kw["fields"]


def test_reply_resolve_action(google):
    replies = google.drive.replies.return_value
    replies.create.return_value.execute.return_value = {"id": "r", "action": "resolve"}
    out = call(google.mcp, "drive_reply_to_comment", {"file": FID, "comment_id": "c1", "resolve": True})
    assert out["action"] == "resolve"
    kw = replies.create.call_args.kwargs
    assert kw["commentId"] == "c1" and kw["body"] == {"content": "", "action": "resolve"}
    call(google.mcp, "drive_reply_to_comment", {"file": FID, "comment_id": "c1", "content": "thanks"})
    assert replies.create.call_args.kwargs["body"] == {"content": "thanks"}


def test_reply_needs_content_or_resolve(google):
    with pytest.raises(ToolError, match="resolve=True"):
        call(google.mcp, "drive_reply_to_comment", {"file": FID, "comment_id": "c1"})
    google.drive.replies.return_value.create.assert_not_called()
