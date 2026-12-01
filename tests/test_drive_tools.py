import base64
import io
from unittest import mock

import anyio
import pytest
from googleapiclient.errors import HttpError
from mcp.server.mcpserver import Context as MCPContext
from mcp.server.mcpserver import Image
from mcp.server.mcpserver.exceptions import ToolError

from conftest import add
from gworkspace_mcp import context
from gworkspace_mcp.server import create_server
from gworkspace_mcp.tools import drive as drive_mod
from gworkspace_mcp.tools import drive_content as dc

FID = "1AbCdEfGhIjKlMnOp"


def call(mcp, name, args):
    """Call a tool through the MCPServer tool manager and return the raw Python result."""
    return anyio.run(mcp._tool_manager.call_tool, name, args, MCPContext(mcp_server=mcp))


class Google:
    """Patched build() that hands out one MagicMock per API name."""

    def __init__(self):
        self.apis: dict[str, mock.MagicMock] = {}

    def __call__(self, api, version, **kwargs):
        return self.apis.setdefault(api, mock.MagicMock(name=api))

    @property
    def drive(self):
        return self.apis.setdefault("drive", mock.MagicMock(name="drive"))

    @property
    def sheets(self):
        return self.apis.setdefault("sheets", mock.MagicMock(name="sheets"))


@pytest.fixture
def google(store, monkeypatch):
    add(store, "llc", "me@llc.com")
    g = Google()

    def fake_download(request, fh=None):
        data = request.data
        if isinstance(data, Exception):
            raise data
        if fh is not None:
            fh.write(data)
            return None
        return data

    monkeypatch.setattr(dc, "download", fake_download)
    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build", side_effect=g):
        g.mcp = create_server(store)
        yield g


def http_error(status=400):
    return HttpError(mock.MagicMock(status=status), b'{"error": {"message": "nope"}}')


def set_meta(g, mime, name="File", size=None):
    meta = {"id": FID, "name": name, "mimeType": mime, "webViewLink": f"https://x/{FID}"}
    if size is not None:
        meta["size"] = str(size)
    g.drive.files.return_value.get.return_value.execute.return_value = meta


# ---- search and recent ----------------------------------------------------------

@pytest.mark.parametrize("query,expected", [
    ("", "trashed = false"),
    ("  ", "trashed = false"),
    ("name contains 'x'", "(name contains 'x') and trashed = false"),
    ("starred or sharedWithMe", "(starred or sharedWithMe) and trashed = false"),
    ("trashed = true", "trashed = true"),
    ("name contains 'x' and trashed = true", "name contains 'x' and trashed = true"),
    ("meeting", "(name contains 'meeting' or fullText contains 'meeting') and trashed = false"),
    ("  q3 budget  ", "(name contains 'q3 budget' or fullText contains 'q3 budget') and trashed = false"),
    ("Bob\\s notes\\x", "(name contains 'Bob\\\\s notes\\\\x' or fullText contains "
                         "'Bob\\\\s notes\\\\x') and trashed = false"),
    ("modifiedTime > '2026-01-01'", "(modifiedTime > '2026-01-01') and trashed = false"),
    ("'abc' in parents", "('abc' in parents) and trashed = false"),
    ("not starred", "(not starred) and trashed = false"),
    ("sharedWithMe", "(sharedWithMe) and trashed = false"),
])
def test_build_files_query(query, expected):
    assert drive_mod.build_files_query(query) == expected


def test_search_files_params(google):
    files = google.drive.files.return_value
    files.list.return_value.execute.return_value = {"files": [{"id": "a"}], "nextPageToken": "n"}
    out = call(google.mcp, "drive_search", {"query": "starred", "page_size": 500, "page_token": "p",
                                            "order_by": "name"})
    assert out == {"files": [{"id": "a"}], "nextPageToken": "n"}
    kw = files.list.call_args.kwargs
    assert kw["q"] == "(starred) and trashed = false"
    assert kw["pageSize"] == 100 and kw["pageToken"] == "p" and kw["orderBy"] == "name"
    assert kw["supportsAllDrives"] and kw["includeItemsFromAllDrives"]
    assert "webViewLink" in kw["fields"] and "owners" not in kw["fields"]


def test_search_plain_text_escapes_quote(google):
    files = google.drive.files.return_value
    files.list.return_value.execute.return_value = {"files": []}
    call(google.mcp, "drive_search", {"query": "O'Brien"})
    # A quote counts as query syntax, so the text passes through unchanged.
    assert files.list.call_args.kwargs["q"] == "(O'Brien) and trashed = false"
    assert drive_mod.escape_query("it's") == "it\\'s"


def test_search_invalid_raw_query_adds_examples(google):
    files = google.drive.files.return_value
    files.list.return_value.execute.side_effect = HttpError(
        mock.MagicMock(status=400), b'{"error": {"message": "Invalid Value"}}')
    with pytest.raises(ToolError) as err:
        call(google.mcp, "drive_search", {"query": "name = budget"})
    msg = str(err.value)
    assert "Google API error 400: Invalid Value. Drive could not parse the query." in msg
    assert "name contains 'budget'" in msg and "fullText contains 'quarterly review'" in msg


def test_search_other_errors_have_no_query_hint(google):
    files = google.drive.files.return_value
    files.list.return_value.execute.side_effect = HttpError(
        mock.MagicMock(status=400), b'{"error": {"message": "Invalid Value"}}')
    with pytest.raises(ToolError) as err:
        call(google.mcp, "drive_search", {"query": "meeting"})
    assert "Drive could not parse" not in str(err.value)
    files.list.return_value.execute.side_effect = HttpError(
        mock.MagicMock(status=500), b'{"error": {"message": "Backend Error"}}')
    with pytest.raises(ToolError) as err:
        call(google.mcp, "drive_search", {"query": "name = budget"})
    assert "Drive could not parse" not in str(err.value)


def test_search_files_rich_metadata(google):
    files = google.drive.files.return_value
    files.list.return_value.execute.return_value = {"files": []}
    out = call(google.mcp, "drive_search", {"rich_metadata": True})
    assert out == {"files": []}
    kw = files.list.call_args.kwargs
    assert "owners(" in kw["fields"] and "lastModifyingUser(" in kw["fields"]
    assert "orderBy" not in kw and "pageToken" not in kw


@pytest.mark.parametrize("order,expected", [("recency", "recency desc"),
                                            ("lastModified", "modifiedTime desc"),
                                            ("lastModifiedByMe", "modifiedByMeTime desc")])
def test_recent_order_mapping(google, order, expected):
    files = google.drive.files.return_value
    files.list.return_value.execute.return_value = {"files": []}
    call(google.mcp, "drive_list_recent", {"order_by": order})
    kw = files.list.call_args.kwargs
    assert kw["orderBy"] == expected and kw["q"] == "trashed = false" and kw["pageSize"] == 10


def test_recent_order_rejects_unknown(google):
    with pytest.raises(ToolError, match="order_by must be one of"):
        call(google.mcp, "drive_list_recent", {"order_by": "size"})


# ---- drive_read_content --------------------------------------------------------

def make_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    return out.getvalue()


def make_docx() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("Plan", level=1)
    doc.add_paragraph("Hello docx")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "a", "b"
    table.cell(1, 0).text, table.cell(1, 1).text = "1", "2"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def make_xlsx() -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["name", "qty"])
    ws.append(["apple", 3])
    wb.create_sheet("Empty")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_pptx() -> bytes:
    from pptx import Presentation

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Hello deck"
    slide.placeholders[1].text = "First point"
    slide.notes_slide.notes_text_frame.text = "Say hi"
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize("mime,maker,expected", [
    (dc.PDF_MIME, lambda: make_pdf("Hello PDF"), ["Page 1", "Hello PDF"]),
    (dc.DOCX_MIME, make_docx, ["# Plan", "Hello docx", "| a | b |", "| 1 | 2 |"]),
    (dc.XLSX_MIME, make_xlsx, ["## Data", "name,qty\napple,3", "## Empty"]),
    (dc.PPTX_MIME, make_pptx, ["## Slide 1", "Hello deck", "First point", "Speaker notes: Say hi"]),
    ("text/plain", lambda: "café \xff".encode("latin-1"), ["caf"]),
    ("application/json", lambda: b'{"a": 1}', ['{"a": 1}']),
    ("text/csv", lambda: b"x,y\n1,2", ["x,y"]),
])
def test_read_binary_types(google, mime, maker, expected):
    set_meta(google, mime, size=100)
    google.drive.files.return_value.get_media.return_value.data = maker()
    out = call(google.mcp, "drive_read_content", {"file": FID})
    for piece in expected:
        assert piece in out["text"], (piece, out["text"])
    assert out["mimeType"] == mime and out["truncated"] is False and out["webViewLink"]
    assert google.drive.files.return_value.get_media.call_args.kwargs["supportsAllDrives"]


def test_read_octet_stream_uses_extension(google):
    set_meta(google, "application/octet-stream", name="notes.md", size=5)
    google.drive.files.return_value.get_media.return_value.data = b"# hi"
    assert call(google.mcp, "drive_read_content", {"file": FID})["text"] == "# hi"


def test_read_google_doc_markdown(google):
    set_meta(google, dc.DOC_MIME)
    google.drive.files.return_value.export_media.return_value.data = b"# Title\n"
    out = call(google.mcp, "drive_read_content", {"file": FID})
    assert out["text"] == "# Title\n"
    google.drive.files.return_value.export_media.assert_called_once_with(fileId=FID, mimeType="text/markdown")


def test_read_google_doc_falls_back_to_plain(google):
    set_meta(google, dc.DOC_MIME)
    md, plain = mock.MagicMock(data=http_error()), mock.MagicMock(data=b"plain")
    google.drive.files.return_value.export_media.side_effect = [md, plain]
    assert call(google.mcp, "drive_read_content", {"file": FID})["text"] == "plain"
    assert google.drive.files.return_value.export_media.call_args.kwargs["mimeType"] == "text/plain"


def test_read_google_slides(google):
    set_meta(google, dc.SLIDES_MIME)
    google.drive.files.return_value.export_media.return_value.data = b"slide text"
    assert call(google.mcp, "drive_read_content", {"file": FID})["text"] == "slide text"
    assert google.drive.files.return_value.export_media.call_args.kwargs["mimeType"] == "text/plain"


def test_read_google_sheet_uses_sheets_api(google):
    set_meta(google, dc.SHEET_MIME)
    ss = google.sheets.spreadsheets.return_value
    ss.get.return_value.execute.return_value = {"sheets": [
        {"properties": {"title": "Q1", "sheetType": "GRID"}},
        {"properties": {"title": "Chart", "sheetType": "OBJECT"}},
        {"properties": {"title": "Bob's", "sheetType": "GRID"}},
    ]}
    ss.values.return_value.batchGet.return_value.execute.return_value = {"valueRanges": [
        {"values": [["a", "b"], ["1", "2,5"]]}, {},
    ]}
    out = call(google.mcp, "drive_read_content", {"file": FID})
    assert out["text"] == '## Q1\n\na,b\n1,"2,5"\n\n## Bob\'s\n\n(empty)'
    kw = ss.values.return_value.batchGet.call_args.kwargs
    assert kw["ranges"] == ["'Q1'", "'Bob''s'"] and kw["valueRenderOption"] == "FORMATTED_VALUE"


def test_read_image_returns_image(google):
    set_meta(google, "image/png", size=10)
    google.drive.files.return_value.get_media.return_value.data = b"\x89PNG..."
    out = call(google.mcp, "drive_read_content", {"file": FID})
    assert isinstance(out, Image) and out.data == b"\x89PNG..." and out._format == "png"


def test_read_drawing_returns_png(google):
    set_meta(google, dc.DRAWING_MIME)
    google.drive.files.return_value.export_media.return_value.data = b"png"
    out = call(google.mcp, "drive_read_content", {"file": FID})
    assert isinstance(out, Image)
    assert google.drive.files.return_value.export_media.call_args.kwargs["mimeType"] == "image/png"


def test_read_unsupported_type(google):
    set_meta(google, "application/zip", size=10)
    google.drive.files.return_value.get_media.return_value.data = AssertionError("downloaded")
    with pytest.raises(ToolError, match="application/zip.*drive_download"):
        call(google.mcp, "drive_read_content", {"file": FID})


def test_read_other_google_type_unsupported(google):
    set_meta(google, "application/vnd.google-apps.form")
    google.drive.files.return_value.export_media.return_value.data = http_error()
    with pytest.raises(ToolError, match="vnd.google-apps.form"):
        call(google.mcp, "drive_read_content", {"file": FID})


def test_read_folder_points_to_search(google):
    set_meta(google, dc.FOLDER_MIME)
    with pytest.raises(ToolError, match="in parents"):
        call(google.mcp, "drive_read_content", {"file": FID})


def test_read_follows_shortcut(google):
    files = google.drive.files.return_value
    files.get.return_value.execute.side_effect = [
        {"id": FID, "name": "link", "mimeType": dc.SHORTCUT_MIME, "shortcutDetails": {"targetId": "TARGET_ID_123"}},
        {"id": "TARGET_ID_123", "name": "real", "mimeType": "text/plain", "size": "2"},
    ]
    files.get_media.return_value.data = b"hi"
    out = call(google.mcp, "drive_read_content", {"file": FID})
    assert out["name"] == "real" and out["text"] == "hi"
    assert files.get_media.call_args.kwargs["fileId"] == "TARGET_ID_123"


def test_read_truncates(google):
    set_meta(google, "text/plain", size=1000)
    google.drive.files.return_value.get_media.return_value.data = b"x" * 1000
    out = call(google.mcp, "drive_read_content", {"file": FID, "max_chars": 100})
    assert out["truncated"] is True
    assert out["text"].startswith("x" * 100 + "\n\n[Truncated: showed 100 of 1000 characters")


def test_read_include_comments(google):
    set_meta(google, "text/plain", size=4)
    google.drive.files.return_value.get_media.return_value.data = b"body"
    google.drive.comments.return_value.list.return_value.execute.return_value = {"comments": [
        {"id": "c1", "author": {"displayName": "Ann", "emailAddress": "ann@x.com"}, "content": "Fix this",
         "quotedFileContent": {"value": "body"}, "resolved": False,
         "replies": [{"id": "r1", "author": {"displayName": "Bob"}, "content": "Done", "action": "resolve"}]},
        {"id": "c2", "author": {"displayName": "Cy"}, "content": "old", "resolved": True, "replies": []},
    ]}
    text = call(google.mcp, "drive_read_content", {"file": FID, "include_comments": True})["text"]
    assert text.startswith("body\n\n## Comments\n")
    assert "- Ann <ann@x.com>: Fix this" in text
    assert '  - On text: "body"' in text
    assert "  - Reply from Bob [resolve]: Done" in text
    assert "old" not in text
    kw = google.drive.comments.return_value.list.call_args.kwargs
    assert "quotedFileContent(value)" in kw["fields"] and "replies(" in kw["fields"]


# ---- drive_download ----------------------------------------------------

def test_download_inline_base64(google):
    set_meta(google, "application/zip", size=3)
    google.drive.files.return_value.get_media.return_value.data = b"abc"
    out = call(google.mcp, "drive_download", {"file": FID})
    assert base64.b64decode(out["base64"]) == b"abc" and out["bytes"] == 3


def test_download_refuses_large_inline_before_fetching(google):
    set_meta(google, "application/zip", size=2 * 1024 * 1024)
    google.drive.files.return_value.get_media.return_value.data = AssertionError("downloaded")
    with pytest.raises(ToolError, match="save_to"):
        call(google.mcp, "drive_download", {"file": FID})


def test_download_refuses_large_export(google):
    set_meta(google, dc.DOC_MIME)
    google.drive.files.return_value.export_media.return_value.data = b"x" * (1024 * 1024 + 1)
    with pytest.raises(ToolError, match="save_to"):
        call(google.mcp, "drive_download", {"file": FID})


def test_download_save_to_directory_adds_export_extension(google, tmp_path):
    set_meta(google, dc.SHEET_MIME, name="Budget/2026")
    google.drive.files.return_value.export_media.return_value.data = b"a,b\n" * 1000000
    out = call(google.mcp, "drive_download", {"file": FID, "save_to": str(tmp_path)})
    path = tmp_path / "Budget_2026.csv"
    assert out == {"path": str(path), "bytes": 4000000, "mimeType": "text/csv"}
    assert path.read_bytes().startswith(b"a,b\n")
    assert google.drive.files.return_value.export_media.call_args.kwargs["mimeType"] == "text/csv"


def test_download_save_to_file_path_and_custom_export(google, tmp_path):
    set_meta(google, dc.DOC_MIME, name="Plan")
    google.drive.files.return_value.export_media.return_value.data = b"%PDF"
    target = tmp_path / "out.pdf"
    out = call(google.mcp, "drive_download",
               {"file": FID, "save_to": str(target), "export_mime_type": dc.PDF_MIME})
    assert out["path"] == str(target) and target.read_bytes() == b"%PDF"


@pytest.mark.parametrize("mime,name,expected", [
    (dc.DOC_MIME, "out.docx", dc.DOCX_MIME),
    (dc.DOC_MIME, "out.MD", "text/markdown"),
    (dc.SHEET_MIME, "out.xlsx", dc.XLSX_MIME),
    (dc.SHEET_MIME, "out.tsv", "text/tab-separated-values"),
    (dc.SLIDES_MIME, "out.pptx", dc.PPTX_MIME),
    (dc.DRAWING_MIME, "out.svg", "image/svg+xml"),
])
def test_download_export_type_from_extension(google, tmp_path, mime, name, expected):
    set_meta(google, mime, name="Plan")
    google.drive.files.return_value.export_media.return_value.data = b"data"
    target = tmp_path / name
    out = call(google.mcp, "drive_download", {"file": FID, "save_to": str(target)})
    assert out == {"path": str(target), "bytes": 4, "mimeType": expected}
    assert google.drive.files.return_value.export_media.call_args.kwargs["mimeType"] == expected


def test_download_refuses_unsupported_extension(google, tmp_path):
    set_meta(google, dc.SHEET_MIME, name="Budget")
    google.drive.files.return_value.export_media.return_value.data = AssertionError("downloaded")
    with pytest.raises(ToolError, match=r"spreadsheet file as \.docx.*\.xlsx, \.ods, \.csv, \.tsv, \.pdf"):
        call(google.mcp, "drive_download", {"file": FID, "save_to": str(tmp_path / "b.docx")})
    assert not (tmp_path / "b.docx").exists()


def test_download_refuses_export_type_that_disagrees_with_extension(google, tmp_path):
    set_meta(google, dc.DOC_MIME, name="Plan")
    google.drive.files.return_value.export_media.return_value.data = AssertionError("downloaded")
    with pytest.raises(ToolError, match="does not match the save_to extension .docx"):
        call(google.mcp, "drive_download",
             {"file": FID, "save_to": str(tmp_path / "p.docx"), "export_mime_type": dc.PDF_MIME})
    google.drive.files.return_value.export_media.return_value.data = b"%PDF"
    out = call(google.mcp, "drive_download",
               {"file": FID, "save_to": str(tmp_path / "p.pdf"), "export_mime_type": dc.PDF_MIME})
    assert out["mimeType"] == dc.PDF_MIME


def test_download_folder_save_to_keeps_default_export(google, tmp_path):
    folder = tmp_path / "out.docx"
    folder.mkdir()
    set_meta(google, dc.DOC_MIME, name="Plan")
    google.drive.files.return_value.export_media.return_value.data = b"text"
    out = call(google.mcp, "drive_download", {"file": FID, "save_to": str(folder)})
    assert out == {"path": str(folder / "Plan.txt"), "bytes": 4, "mimeType": "text/plain"}


def test_download_save_to_missing_folder(google, tmp_path):
    set_meta(google, "text/plain", size=1)
    with pytest.raises(ToolError, match="does not exist"):
        call(google.mcp, "drive_download", {"file": FID, "save_to": str(tmp_path / "no" / "f.txt")})


def test_download_failure_removes_partial_file(google, tmp_path):
    set_meta(google, "text/plain", name="a.txt", size=1)
    google.drive.files.return_value.get_media.return_value.data = http_error(500)
    with pytest.raises(ToolError, match="500"):
        call(google.mcp, "drive_download", {"file": FID, "save_to": str(tmp_path)})
    assert not (tmp_path / "a.txt").exists()


def test_download_revision_of_binary(google):
    set_meta(google, "application/pdf", size=3)
    google.drive.revisions.return_value.get_media.return_value.data = b"old"
    out = call(google.mcp, "drive_download", {"file": FID, "revision_id": "r7"})
    assert base64.b64decode(out["base64"]) == b"old"
    google.drive.revisions.return_value.get_media.assert_called_once_with(fileId=FID, revisionId="r7")


def test_download_refuses_revision_of_native(google):
    set_meta(google, dc.DOC_MIME)
    with pytest.raises(ToolError, match="older revision"):
        call(google.mcp, "drive_download", {"file": FID, "revision_id": "r7"})


def test_download_refuses_export_type_for_binary(google):
    set_meta(google, "application/pdf", size=3)
    with pytest.raises(ToolError, match="export_mime_type only applies"):
        call(google.mcp, "drive_download", {"file": FID, "export_mime_type": "text/plain"})


# ---- other read tools ---------------------------------------------------------

def test_permissions_paginate(google):
    perms = google.drive.permissions.return_value
    perms.list.return_value.execute.side_effect = [
        {"permissions": [{"id": "1"}], "nextPageToken": "t"}, {"permissions": [{"id": "2"}]}]
    out = call(google.mcp, "drive_get_permissions", {"file": FID})
    assert out == {"permissions": [{"id": "1"}, {"id": "2"}]}
    assert perms.list.call_args.kwargs["pageToken"] == "t"
    assert "expirationTime" in perms.list.call_args.kwargs["fields"]


def test_list_revisions(google):
    google.drive.revisions.return_value.list.return_value.execute.return_value = {"revisions": [{"id": "r1"}]}
    assert call(google.mcp, "drive_list_revisions", {"file": FID}) == {"revisions": [{"id": "r1"}]}
    assert "keepForever" in google.drive.revisions.return_value.list.call_args.kwargs["fields"]


def test_shared_drives(google):
    drives = google.drive.drives.return_value
    drives.list.return_value.execute.return_value = {"drives": [{"id": "d"}]}
    assert call(google.mcp, "drive_list_shared_drives", {"query": "name contains 'Fin'"}) == {"drives": [{"id": "d"}]}
    assert drives.list.call_args.kwargs["q"] == "name contains 'Fin'"
    call(google.mcp, "drive_list_shared_drives", {})
    assert "q" not in drives.list.call_args.kwargs
    drives.get.return_value.execute.return_value = {"id": "d", "name": "Fin"}
    assert call(google.mcp, "drive_get_shared_drive", {"shared_drive_id": "d"})["name"] == "Fin"


def test_get_file_metadata_fields(google):
    set_meta(google, "text/plain")
    call(google.mcp, "drive_get_metadata", {"file": FID, "rich_metadata": True})
    kw = google.drive.files.return_value.get.call_args.kwargs
    assert "capabilities(" in kw["fields"] and "owners(" in kw["fields"] and kw["supportsAllDrives"]
