import json
from unittest import mock

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from conftest import FAKE_TOKEN, add
from gworkspace_mcp import context
from gworkspace_mcp.config import READ_WRITE_SCOPES, Account
from gworkspace_mcp.server import create_server
from gworkspace_mcp.tools.docs_outline import find_text, outline, paragraph_text

DOC_ID = "1AbCdEfGhIjKlMnOp"


def run(text, start, **extra):
    return {"startIndex": start, "endIndex": start + len(text), "textRun": {"content": text, **extra}}


def para(elements, style="NORMAL_TEXT", bullet=None):
    p = {"elements": elements, "paragraphStyle": {"namedStyleType": style}}
    if bullet is not None:
        p["bullet"] = bullet
    return {"startIndex": elements[0]["startIndex"], "endIndex": elements[-1]["endIndex"], "paragraph": p}


def cell(text, start):
    return {"startIndex": start, "endIndex": start + 1 + len(text),
            "content": [para([run(text, start + 1)])]}


FIXTURE = {
    "documentId": DOC_ID,
    "title": "Plan",
    "revisionId": "rev-1",
    "tabs": [
        {"tabProperties": {"tabId": "t.main", "title": "Main", "index": 0},
         "documentTab": {"body": {"content": [
             {"endIndex": 1, "sectionBreak": {"sectionStyle": {}}},
             para([run("Title\n", 1)], style="HEADING_1"),
             para([run("Item ", 7), run("bold", 12, textStyle={"bold": True}), run("\n", 16)],
                  bullet={"listId": "kix.list1", "nestingLevel": 1}),
             {"startIndex": 17, "endIndex": 28, "table": {"rows": 1, "columns": 2, "tableRows": [
                 {"startIndex": 18, "endIndex": 27, "tableCells": [cell("A1\n", 19), cell("B1\n", 23)]}]}},
             para([run("Hello ", 28), run("new ", 34, suggestedInsertionIds=["suggest.1"]),
                   run("world\n", 38)]),
         ]}},
         "childTabs": [
             {"tabProperties": {"tabId": "t.notes", "title": "Notes", "index": 0,
                                "parentTabId": "t.main", "nestingLevel": 1},
              "documentTab": {"body": {"content": [
                  para([run("Hello ", 1),
                        run("again", 7, textStyle={"link": {"url": "https://example.com"}}),
                        run("\n", 12)]),
              ]}}},
         ]},
    ],
}


def call(mcp, name, args):
    return anyio.run(mcp.call_tool, name, args)


def structured(result):
    """Return the tool's dict result, whether MCPServer gives structured output or JSON text."""
    data = result.structured_content
    if isinstance(data, dict) and "result" not in data:
        return data
    return json.loads(result.content[0].text)


@pytest.fixture
def docs(store):
    add(store, "llc", "me@llc.com")
    creds = mock.MagicMock(valid=True)
    with mock.patch.object(context, "credentials_for", return_value=creds), \
            mock.patch.object(context, "build") as build:
        yield create_server(store), build


# The outline walker on fixture JSON.

def test_outline_lists_tabs_and_elements():
    out = outline(FIXTURE)
    assert out["documentId"] == DOC_ID and out["revisionId"] == "rev-1"
    assert out["tabId"] == "t.main"
    assert [t["tabId"] for t in out["tabs"]] == ["t.main", "t.notes"]
    assert out["tabs"][1]["title"] == "Notes" and out["tabs"][1]["parentTabId"] == "t.main"
    kinds = [e["kind"] for e in out["elements"]]
    assert kinds == ["section_break", "paragraph", "paragraph", "table", "paragraph"]
    assert out["elements"][0] == {"kind": "section_break", "startIndex": 0, "endIndex": 1}
    heading = out["elements"][1]
    assert heading["namedStyleType"] == "HEADING_1" and heading["headingLevel"] == 1
    assert (heading["startIndex"], heading["endIndex"], heading["text"]) == (1, 7, "Title")
    bullet = out["elements"][2]
    assert bullet["bulletNestingLevel"] == 1 and bullet["text"] == "Item bold"
    assert "namedStyleType" not in bullet


def test_outline_table_cells():
    table = outline(FIXTURE)["elements"][3]
    assert (table["rows"], table["columns"], table["startIndex"], table["endIndex"]) == (1, 2, 17, 28)
    assert table["cells"] == [
        {"row": 0, "column": 0, "startIndex": 19, "endIndex": 23, "text": "A1"},
        {"row": 0, "column": 1, "startIndex": 23, "endIndex": 27, "text": "B1"},
    ]


def test_outline_marks_suggestions():
    assert outline(FIXTURE)["elements"][4]["text"] == "Hello [+new ]world"
    deleted = {"elements": [run("gone\n", 1, suggestedDeletionIds=["s"])]}
    assert paragraph_text(deleted) == "[-gone]"


def test_outline_second_tab_and_unknown_tab():
    out = outline(FIXTURE, "t.notes")
    assert out["tabId"] == "t.notes" and out["elements"][0]["text"] == "Hello again"
    with pytest.raises(ValueError, match="t.main, t.notes"):
        outline(FIXTURE, "t.missing")


def test_outline_truncates_long_text():
    long_doc = {"tabs": [{"tabProperties": {"tabId": "t"}, "documentTab": {"body": {"content": [
        para([run("x" * 300 + "\n", 1)])]}}}]}
    text = outline(long_doc)["elements"][0]["text"]
    assert len(text) == 200 and text.endswith("…")


def test_outline_without_tabs_uses_body():
    legacy = {"documentId": "d", "body": {"content": [para([run("Hi\n", 1)])]}}
    out = outline(legacy)
    assert out["tabId"] is None and out["tabs"] == [] and out["elements"][0]["text"] == "Hi"


# find with absolute indexes.

def test_find_reports_absolute_indexes_and_style():
    res = find_text(FIXTURE, "Hello")
    assert res["count"] == 1 and res["revisionId"] == "rev-1"
    m = res["matches"][0]
    assert (m["startIndex"], m["endIndex"]) == (28, 33)
    assert m["bold"] is False and m["italic"] is False and m["link"] is None and m["inSuggestion"] is False


def test_find_spans_runs_with_mixed_bold():
    m = find_text(FIXTURE, "Item bold")["matches"][0]
    assert (m["startIndex"], m["endIndex"], m["bold"]) == (7, 16, "mixed")
    m = find_text(FIXTURE, "bold")["matches"][0]
    assert (m["startIndex"], m["endIndex"], m["bold"]) == (12, 16, True)


def test_find_in_suggestion_and_table_cells():
    m = find_text(FIXTURE, "new")["matches"][0]
    assert (m["startIndex"], m["endIndex"]) == (34, 37)
    assert m["inSuggestion"] is True and m["suggestion"] == "insertion"
    cells = find_text(FIXTURE, "1")["matches"]
    assert [(c["startIndex"], c["endIndex"]) for c in cells] == [(21, 22), (25, 26)]
    assert find_text(FIXTURE, "A1\nB1")["count"] == 0


def test_find_in_other_tab_reports_link():
    m = find_text(FIXTURE, "again", "t.notes")["matches"][0]
    assert (m["startIndex"], m["endIndex"], m["link"]) == (7, 12, "https://example.com")


def test_find_counts_utf16_units():
    emoji = {"tabs": [{"tabProperties": {"tabId": "t"}, "documentTab": {"body": {"content": [
        para([{"startIndex": 1, "endIndex": 8, "textRun": {"content": "\U0001F600 hey\n"}}])]}}}]}
    m = find_text(emoji, "hey")["matches"][0]
    assert (m["startIndex"], m["endIndex"]) == (4, 7)


# Tools through the server with a mocked Google client.

def test_read_doc_passes_parameters(docs):
    mcp, build = docs
    documents = build.return_value.documents.return_value
    documents.get.return_value.execute.return_value = {"documentId": DOC_ID, "revisionId": "r"}
    call(mcp, "docs_read", {"doc": f"https://docs.google.com/document/d/{DOC_ID}/edit",
                           "fields": "revisionId", "include_tabs_content": False,
                           "suggestions_view_mode": "PREVIEW_WITHOUT_SUGGESTIONS"})
    build.assert_called_once_with("docs", "v1", http=mock.ANY, cache_discovery=False)
    documents.get.assert_called_once_with(documentId=DOC_ID, includeTabsContent=False,
                                          suggestionsViewMode="PREVIEW_WITHOUT_SUGGESTIONS",
                                          fields="revisionId")


def test_read_doc_defaults(docs):
    mcp, build = docs
    documents = build.return_value.documents.return_value
    documents.get.return_value.execute.return_value = {"documentId": DOC_ID}
    call(mcp, "docs_read", {"doc": DOC_ID})
    documents.get.assert_called_once_with(documentId=DOC_ID, includeTabsContent=True)


def test_read_doc_rejects_bad_suggestions_mode(docs):
    mcp, build = docs
    with pytest.raises(ToolError, match="SUGGESTIONS_INLINE"):
        call(mcp, "docs_read", {"doc": DOC_ID, "suggestions_view_mode": "inline"})
    build.return_value.documents.return_value.get.assert_not_called()


def test_get_doc_outline_tool(docs):
    mcp, build = docs
    documents = build.return_value.documents.return_value
    documents.get.return_value.execute.return_value = FIXTURE
    out = structured(call(mcp, "docs_outline", {"doc": DOC_ID}))
    documents.get.assert_called_once_with(documentId=DOC_ID, includeTabsContent=True)
    assert out["elements"][4]["text"] == "Hello [+new ]world"
    found = structured(call(mcp, "docs_outline", {"doc": DOC_ID, "find": "again", "tab_id": "t.notes"}))
    assert found["matches"] == [{"startIndex": 7, "endIndex": 12, "bold": False, "italic": False,
                                 "link": "https://example.com", "inSuggestion": False}]


@pytest.mark.parametrize("ids,control", [
    ({"required_revision_id": "rev-1"}, {"requiredRevisionId": "rev-1"}),
    ({"target_revision_id": "rev-0"}, {"targetRevisionId": "rev-0"}),
    ({}, None),
])
def test_update_doc_write_control(docs, ids, control):
    mcp, build = docs
    documents = build.return_value.documents.return_value
    documents.batchUpdate.return_value.execute.return_value = {
        "documentId": DOC_ID, "replies": [{}], "writeControl": {"requiredRevisionId": "rev-2"}}
    reqs = [{"insertText": {"location": {"index": 1}, "text": "Hi"}}]
    out = structured(call(mcp, "docs_batch_update", {"doc": DOC_ID, "requests": reqs, **ids}))
    body = documents.batchUpdate.call_args.kwargs["body"]
    assert body["requests"] == reqs
    assert body.get("writeControl") == control
    assert out["requiredRevisionId"] == "rev-2" and out["replies"] == [{}]


def test_update_doc_rejects_both_revision_ids(docs):
    mcp, build = docs
    with pytest.raises(ToolError, match="not both"):
        call(mcp, "docs_batch_update", {"doc": DOC_ID, "requests": [{"insertText": {}}],
                                 "required_revision_id": "a", "target_revision_id": "b"})
    build.return_value.documents.return_value.batchUpdate.assert_not_called()


def test_update_doc_rejects_empty_requests(docs):
    mcp, _ = docs
    with pytest.raises(ToolError, match="non-empty"):
        call(mcp, "docs_batch_update", {"doc": DOC_ID, "requests": []})


@pytest.mark.parametrize("tab_id,location", [(None, {}), ("t.notes", {"tabId": "t.notes"})])
def test_append_text_tab_id(docs, tab_id, location):
    mcp, build = docs
    documents = build.return_value.documents.return_value
    args = {"doc": DOC_ID, "text": "\nmore"}
    if tab_id:
        args["tab_id"] = tab_id
    call(mcp, "docs_append_text", args)
    body = documents.batchUpdate.call_args.kwargs["body"]
    assert body == {"requests": [{"insertText": {"text": "\nmore", "endOfSegmentLocation": location}}]}


@pytest.mark.parametrize("tab_id", [None, "t.notes"])
def test_replace_text_tab_id(docs, tab_id):
    mcp, build = docs
    documents = build.return_value.documents.return_value
    documents.batchUpdate.return_value.execute.return_value = {
        "replies": [{"replaceAllText": {"occurrencesChanged": 3}}]}
    args = {"doc": DOC_ID, "find": "a", "replace": "b"}
    if tab_id:
        args["tab_id"] = tab_id
    out = structured(call(mcp, "docs_replace_text", args))
    req = documents.batchUpdate.call_args.kwargs["body"]["requests"][0]["replaceAllText"]
    assert req["containsText"] == {"text": "a", "matchCase": True} and req["replaceText"] == "b"
    if tab_id:
        assert req["tabsCriteria"] == {"tabIds": ["t.notes"]}
    else:
        assert "tabsCriteria" not in req
    assert out["occurrences_changed"] == 3


@pytest.mark.parametrize("name,args", [("docs_append_text", {"text": "hi"}),
                                       ("docs_replace_text", {"find": "a", "replace": "b"})])
def test_doc_writes_build_link_without_drive(store, name, args):
    """Reviewer repro: the Drive link lookup failed after the write, so the model retried and duplicated it."""
    store.save(Account("nodrive", "nd@x.com", False,
                       {**FAKE_TOKEN, "scopes": [s for s in READ_WRITE_SCOPES if "auth/drive" not in s]},
                       services=["drive", "docs"]))
    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build") as build:
        out = structured(call(create_server(store), name, {"doc": DOC_ID, "account": "nodrive", **args}))
    assert out["webViewLink"] == f"https://docs.google.com/document/d/{DOC_ID}/edit"
    assert [c.args[0] for c in build.call_args_list] == ["docs"]
    assert build.return_value.documents.return_value.batchUpdate.call_count == 1


WRITE_CALLS = [
    ("docs_batch_update", {"doc": DOC_ID, "requests": [{"insertText": {"text": "x", "location": {"index": 1}}}]}),
    ("docs_append_text", {"doc": DOC_ID, "text": "x", "tab_id": "t.notes"}),
    ("docs_replace_text", {"doc": DOC_ID, "find": "a", "replace": "b", "tab_id": "t.notes"}),
]


@pytest.mark.parametrize("name,args", WRITE_CALLS)
def test_read_only_refuses_doc_writes(store, name, args):
    add(store, "personal", "me@gmail.com", read_only=True)
    with mock.patch.object(context, "build") as build, \
            mock.patch.object(context, "credentials_for") as creds:
        with pytest.raises(ToolError, match="read-only"):
            call(create_server(store), name, {**args, "account": "personal"})
        build.assert_not_called()
        creds.assert_not_called()
