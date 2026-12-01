import base64
import json
from unittest import mock

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ImageContent, TextContent

from conftest import add
from gworkspace_mcp import context
from gworkspace_mcp.server import create_server
from gworkspace_mcp.tools import slides

PRES = "1AbCdEfGhIjKlMnOpQr"
PNG = b"\x89PNG\r\n\x1a\nfake"

WRITE_CALLS = [
    ("slides_batch_update", {"presentation": PRES, "requests": [{"deleteObject": {"objectId": "abcde"}}]}),
    ("slides_replace_text", {"presentation": PRES, "find": "a", "replace": "b"}),
    ("slides_create", {"title": "t"}),
]


def call(mcp, name, args):
    return anyio.run(mcp.call_tool, name, args)


def data(mcp, name, args):
    """Call a tool that returns a dict and parse its JSON text content."""
    result = call(mcp, name, args)
    return json.loads(result.content[0].text)


@pytest.fixture
def api(store):
    add(store, "llc", "me@llc.com")
    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build") as build:
        yield create_server(store), build


def test_slides_tools_registered_with_account(store):
    tools = {t.name: t for t in anyio.run(create_server(store).list_tools)}
    for name in ("slides_read", "slides_outline", "slides_read_page",
                 "slides_page_thumbnail", "slides_batch_update",
                 "slides_replace_text", "slides_create"):
        assert "account" in tools[name].input_schema["properties"], name


@pytest.mark.parametrize("name,args", WRITE_CALLS)
def test_read_only_blocks_slides_writes(store, name, args):
    add(store, "personal", "me@gmail.com", read_only=True)
    with mock.patch.object(context, "build") as build, \
            mock.patch.object(context, "credentials_for") as creds:
        with pytest.raises(ToolError, match="read-only"):
            call(create_server(store), name, {**args, "account": "personal"})
        build.assert_not_called()
        creds.assert_not_called()


def test_read_presentation_passes_fields_and_resolves_url(api):
    mcp, build = api
    pres = build.return_value.presentations.return_value
    pres.get.return_value.execute.return_value = {"presentationId": PRES}
    call(mcp, "slides_read", {"presentation": f"https://docs.google.com/presentation/d/{PRES}/edit",
                                    "fields": "slides(objectId)"})
    pres.get.assert_called_once_with(presentationId=PRES, fields="slides(objectId)")
    build.assert_called_once()
    assert build.call_args.args == ("slides", "v1")


def test_read_slide_page(api):
    mcp, build = api
    pages = build.return_value.presentations.return_value.pages.return_value
    pages.get.return_value.execute.return_value = {"objectId": "p1"}
    call(mcp, "slides_read_page", {"presentation": PRES, "page_id": "p1"})
    pages.get.assert_called_once_with(presentationId=PRES, pageObjectId="p1")


def test_outline_tool(api):
    mcp, build = api
    build.return_value.presentations.return_value.get.return_value.execute.return_value = {
        "presentationId": PRES, "title": "Deck", "revisionId": "rev1",
        "pageSize": {"width": {"magnitude": 9144000, "unit": "EMU"},
                     "height": {"magnitude": 5143500, "unit": "EMU"}},
    }
    structured = data(mcp, "slides_outline", {"presentation": PRES})
    assert structured["revisionId"] == "rev1"
    assert structured["pageSize"] == {"width": 720.0, "height": 405.0}


def test_thumbnail_returns_image_content(api, tmp_path):
    mcp, build = api
    pages = build.return_value.presentations.return_value.pages.return_value
    pages.getThumbnail.return_value.execute.return_value = {"contentUrl": "https://lh3.example/x", "width": 1600}
    with mock.patch.object(slides, "_download", return_value=PNG) as dl:
        result = call(mcp, "slides_page_thumbnail",
                      {"presentation": PRES, "page_id": "p1", "size": "medium", "save_to": str(tmp_path)})
    dl.assert_called_once_with("https://lh3.example/x")
    pages.getThumbnail.assert_called_once_with(
        presentationId=PRES, pageObjectId="p1",
        thumbnailProperties_thumbnailSize="MEDIUM", thumbnailProperties_mimeType="PNG")
    texts = [c for c in result.content if isinstance(c, TextContent)]
    images = [c for c in result.content if isinstance(c, ImageContent)]
    assert len(result.content) == 2 and len(texts) == 1 and len(images) == 1
    assert json.loads(texts[0].text) == {"path": str(tmp_path / "p1.png"), "bytes": len(PNG)}
    assert images[0].mime_type == "image/png"
    assert base64.b64decode(images[0].data) == PNG
    assert (tmp_path / "p1.png").read_bytes() == PNG
    assert result.structured_content is None


def test_thumbnail_without_save_to_returns_only_image(api):
    mcp, build = api
    pages = build.return_value.presentations.return_value.pages.return_value
    pages.getThumbnail.return_value.execute.return_value = {"contentUrl": "https://lh3.example/x"}
    with mock.patch.object(slides, "_download", return_value=PNG):
        result = call(mcp, "slides_page_thumbnail", {"presentation": PRES, "page_id": "p1"})
    assert len(result.content) == 1 and isinstance(result.content[0], ImageContent)
    assert base64.b64decode(result.content[0].data) == PNG
    tools = {t.name: t for t in anyio.run(mcp.list_tools)}
    assert tools["slides_page_thumbnail"].output_schema is None


def test_thumbnail_save_to_file_path(api, tmp_path):
    mcp, build = api
    pages = build.return_value.presentations.return_value.pages.return_value
    pages.getThumbnail.return_value.execute.return_value = {"contentUrl": "https://lh3.example/x"}
    target = tmp_path / "slide.png"
    with mock.patch.object(slides, "_download", return_value=PNG):
        call(mcp, "slides_page_thumbnail", {"presentation": PRES, "page_id": "p1", "save_to": str(target)})
    assert target.read_bytes() == PNG


def test_thumbnail_refuses_missing_folder_and_existing_file(api, tmp_path):
    mcp, build = api
    pages = build.return_value.presentations.return_value.pages.return_value
    pages.getThumbnail.return_value.execute.return_value = {"contentUrl": "https://lh3.example/x"}
    with mock.patch.object(slides, "_download", return_value=PNG) as dl:
        with pytest.raises(ToolError, match="does not exist"):
            call(mcp, "slides_page_thumbnail",
                 {"presentation": PRES, "page_id": "p1", "save_to": str(tmp_path / "sub" / "slide.png")})
        dl.assert_not_called()
        assert not (tmp_path / "sub").exists()
        existing = tmp_path / "keep.png"
        existing.write_bytes(b"old")
        with pytest.raises(ToolError, match="already exists"):
            call(mcp, "slides_page_thumbnail", {"presentation": PRES, "page_id": "p1", "save_to": str(existing)})
        assert existing.read_bytes() == b"old"
        call(mcp, "slides_page_thumbnail",
             {"presentation": PRES, "page_id": "p1", "save_to": str(existing), "overwrite": True})
        assert existing.read_bytes() == PNG


def test_thumbnail_rejects_bad_size(api):
    mcp, build = api
    with mock.patch.object(slides, "_download") as dl:
        with pytest.raises(ToolError, match="LARGE, MEDIUM, SMALL"):
            call(mcp, "slides_page_thumbnail", {"presentation": PRES, "page_id": "p1", "size": "HUGE"})
    dl.assert_not_called()
    build.return_value.presentations.return_value.pages.return_value.getThumbnail.assert_not_called()


def test_download_refuses_non_https():
    with pytest.raises(ValueError):
        slides._download("http://example.com/x")


def test_update_presentation_write_control(api):
    mcp, build = api
    pres = build.return_value.presentations.return_value
    pres.batchUpdate.return_value.execute.return_value = {
        "replies": [{}], "writeControl": {"requiredRevisionId": "rev2"}}
    reqs = [{"insertText": {"objectId": "title1", "text": "Hi"}}]
    out = data(mcp, "slides_batch_update",
                  {"presentation": PRES, "requests": reqs, "required_revision_id": "rev1"})
    pres.batchUpdate.assert_called_once_with(
        presentationId=PRES, body={"requests": reqs, "writeControl": {"requiredRevisionId": "rev1"}})
    assert out == {"replies": [{}], "requiredRevisionId": "rev2"}


def test_update_presentation_without_revision(api):
    mcp, build = api
    pres = build.return_value.presentations.return_value
    pres.batchUpdate.return_value.execute.return_value = {}
    reqs = [{"replaceAllText": {"containsText": {"text": "a"}, "replaceText": "b"}}]
    call(mcp, "slides_batch_update", {"presentation": PRES, "requests": reqs})
    assert pres.batchUpdate.call_args.kwargs["body"] == {"requests": reqs}


def test_replace_text_with_page_ids(api):
    mcp, build = api
    pres = build.return_value.presentations.return_value
    pres.batchUpdate.return_value.execute.return_value = {
        "replies": [{"replaceAllText": {"occurrencesChanged": 3}}]}
    out = data(mcp, "slides_replace_text",
                  {"presentation": PRES, "find": "Q1", "replace": "Q2", "match_case": False,
                   "page_ids": ["s1", "s2"]})
    assert out == {"occurrencesChanged": 3}
    assert pres.batchUpdate.call_args.kwargs["body"] == {"requests": [{"replaceAllText": {
        "containsText": {"text": "Q1", "matchCase": False}, "replaceText": "Q2",
        "pageObjectIds": ["s1", "s2"]}}]}


def test_replace_text_zero_when_missing(api):
    mcp, build = api
    pres = build.return_value.presentations.return_value
    pres.batchUpdate.return_value.execute.return_value = {"replies": [{"replaceAllText": {}}]}
    out = data(mcp, "slides_replace_text", {"presentation": PRES, "find": "x", "replace": "y"})
    assert out == {"occurrencesChanged": 0}
    assert "pageObjectIds" not in pres.batchUpdate.call_args.kwargs["body"]["requests"][0]["replaceAllText"]


CREATED = {
    "presentationId": "NEWPRES12345", "title": "Deck", "revisionId": "r0",
    "slides": [{"objectId": "p", "pageElements": [
        {"objectId": "i0", "shape": {"shapeType": "TEXT_BOX", "placeholder": {"type": "CENTERED_TITLE"}}},
        {"objectId": "i1", "shape": {"shapeType": "TEXT_BOX", "placeholder": {"type": "SUBTITLE"}}},
    ]}],
}


def test_create_presentation_without_folder(api):
    mcp, build = api
    build.return_value.presentations.return_value.create.return_value.execute.return_value = CREATED
    out = data(mcp, "slides_create", {"title": "Deck"})
    build.return_value.presentations.return_value.create.assert_called_once_with(body={"title": "Deck"})
    build.return_value.files.assert_not_called()
    assert out["url"] == "https://docs.google.com/presentation/d/NEWPRES12345/edit"
    assert out["firstSlide"] == {"objectId": "p", "placeholders": [
        {"objectId": "i0", "type": "CENTERED_TITLE"}, {"objectId": "i1", "type": "SUBTITLE"}]}


def test_create_presentation_in_folder(api):
    mcp, build = api
    client = build.return_value
    client.presentations.return_value.create.return_value.execute.return_value = CREATED
    files = client.files.return_value
    files.get.return_value.execute.return_value = {"parents": ["root1"]}
    files.update.return_value.execute.return_value = {"id": "NEWPRES12345", "parents": ["FOLDER12345"]}
    out = data(mcp, "slides_create", {
        "title": "Deck", "parent_id": "https://drive.google.com/drive/folders/FOLDER12345"})
    assert [c.args[0] for c in build.call_args_list] == ["slides", "drive"]
    kwargs = files.update.call_args.kwargs
    assert kwargs["fileId"] == "NEWPRES12345"
    assert kwargs["addParents"] == "FOLDER12345"
    assert kwargs["removeParents"] == "root1"
    assert kwargs["supportsAllDrives"] is True
    assert out["presentationId"] == "NEWPRES12345"
