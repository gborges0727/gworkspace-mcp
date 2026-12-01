import json
from unittest import mock

import anyio
import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from conftest import add
from gworkspace_mcp import context
from gworkspace_mcp.context import Context
from gworkspace_mcp.tools import sheets as sheets_module

SID = "1AbCdEfGhIjKlMnOpQrStUv"
URL = f"https://docs.google.com/spreadsheets/d/{SID}/edit#gid=0"


def make_server(store):
    mcp = MCPServer("test")
    sheets_module.register(mcp, Context(store))
    return mcp


def call(mcp, name, args):
    return anyio.run(mcp.call_tool, name, args)


def result(res):
    """Return the tool's return value from an MCPServer call_tool response."""
    if res.structured_content is not None:
        return res.structured_content.get("result", res.structured_content)
    return json.loads(res.content[0].text)


@pytest.fixture
def api(store):
    """Yield (mcp, build mock) with one read-write account and no network."""
    add(store, "llc", "me@llc.com")
    with mock.patch.object(context, "credentials_for", return_value=mock.MagicMock(valid=True)), \
            mock.patch.object(context, "build") as build:
        yield make_server(store), build


def spreadsheets(build):
    return build.return_value.spreadsheets.return_value


def values(build):
    return spreadsheets(build).values.return_value


WRITE_CALLS = [
    ("sheets_update_values", {"spreadsheet": SID, "range": "A1", "values": [[1]]}),
    ("sheets_update_formulas", {"spreadsheet": SID, "range": "A1", "formulas": [["=1"]]}),
    ("sheets_batch_update_values", {"spreadsheet": SID, "data": [{"range": "A1", "values": [[1]]}]}),
    ("sheets_append_values", {"spreadsheet": SID, "range": "A1", "values": [[1]]}),
    ("sheets_clear_values", {"spreadsheet": SID, "ranges": ["A1"]}),
    ("sheets_batch_update", {"spreadsheet": SID, "requests": [{"addSheet": {}}]}),
    ("sheets_insert_dimension", {"spreadsheet": SID, "sheet_id": 0, "dimension": "ROWS",
                          "start_index": 0, "end_index": 1}),
    ("sheets_create", {"title": "t"}),
]


def test_every_tool_is_registered_and_takes_account(store):
    tools = {t.name: t for t in anyio.run(make_server(store).list_tools)}
    expected = {name for name, _ in WRITE_CALLS} | {"sheets_get", "sheets_get_values", "sheets_a1_to_grid_range"}
    assert set(tools) == expected
    for t in tools.values():
        assert "account" in t.input_schema["properties"], t.name


@pytest.mark.parametrize("name,args", WRITE_CALLS)
def test_read_only_refuses_writes_without_api_calls(store, name, args):
    add(store, "personal", "me@gmail.com", read_only=True)
    with mock.patch.object(context, "build") as build, \
            mock.patch.object(context, "credentials_for") as creds:
        with pytest.raises(ToolError, match="read-only"):
            call(make_server(store), name, {**args, "account": "personal"})
        build.assert_not_called()
        creds.assert_not_called()


def test_get_spreadsheet_default_fields_and_url(api):
    mcp, build = api
    spreadsheets(build).get.return_value.execute.return_value = {"spreadsheetId": SID}
    call(mcp, "sheets_get", {"spreadsheet": URL})
    build.assert_called_once_with("sheets", "v4", credentials=mock.ANY, cache_discovery=False)
    kwargs = spreadsheets(build).get.call_args.kwargs
    assert kwargs == {"spreadsheetId": SID, "includeGridData": False,
                      "fields": "spreadsheetId,properties.title,properties.locale,properties.timeZone,"
                                "sheets.properties,spreadsheetUrl"}


def test_get_spreadsheet_joins_fields_and_passes_ranges(api):
    mcp, build = api
    spreadsheets(build).get.return_value.execute.return_value = {}
    call(mcp, "sheets_get", {"spreadsheet": SID, "fields": ["namedRanges", "sheets.data"],
                                  "ranges": ["Sheet1!A1:B2"], "include_grid_data": True})
    kwargs = spreadsheets(build).get.call_args.kwargs
    assert kwargs["fields"] == "namedRanges,sheets.data"
    assert kwargs["ranges"] == ["Sheet1!A1:B2"] and kwargs["includeGridData"] is True


def test_get_spreadsheet_grid_data_default_fields_include_data(api):
    mcp, build = api
    spreadsheets(build).get.return_value.execute.return_value = {}
    call(mcp, "sheets_get", {"spreadsheet": SID, "ranges": ["A1:B2"], "include_grid_data": True})
    assert spreadsheets(build).get.call_args.kwargs["fields"].endswith(",sheets.data")


def test_get_spreadsheet_refuses_grid_data_without_ranges(api):
    mcp, build = api
    with pytest.raises(ToolError, match="tight ranges"):
        call(mcp, "sheets_get", {"spreadsheet": SID, "include_grid_data": True})
    spreadsheets(build).get.assert_not_called()


def test_get_values_handles_empty_range(api):
    mcp, build = api
    values(build).batchGet.return_value.execute.return_value = {"valueRanges": [
        {"range": "Sheet1!A1:B2", "values": [["a", "b"]]},
        {"range": "Sheet1!Z1:Z9", "majorDimension": "ROWS"},
    ]}
    out = result(call(mcp, "sheets_get_values", {"spreadsheet": SID, "ranges": ["A1:B2", "Z1:Z9"],
                                          "value_render": "FORMULA", "major_dimension": "COLUMNS"}))
    assert out == [{"range": "Sheet1!A1:B2", "values": [["a", "b"]]},
                   {"range": "Sheet1!Z1:Z9", "values": []}]
    kwargs = values(build).batchGet.call_args.kwargs
    assert kwargs["valueRenderOption"] == "FORMULA" and kwargs["majorDimension"] == "COLUMNS"
    assert kwargs["dateTimeRenderOption"] == "FORMATTED_STRING"


@pytest.mark.parametrize("name,args", [
    ("sheets_get_values", {"spreadsheet": SID, "ranges": ["A1"], "value_render": "RAW"}),
    ("sheets_get_values", {"spreadsheet": SID, "ranges": ["A1"], "major_dimension": "ROW"}),
    ("sheets_get_values", {"spreadsheet": SID, "ranges": []}),
    ("sheets_update_values", {"spreadsheet": SID, "range": "A1", "values": [[1]], "value_input_option": "PARSED"}),
    ("sheets_batch_update_values", {"spreadsheet": SID, "data": [{"range": "A1"}]}),
    ("sheets_batch_update_values", {"spreadsheet": SID, "data": [{"range": "A1", "values": [[1]]}],
                             "value_input_option": "FORMULA"}),
    ("sheets_append_values", {"spreadsheet": SID, "range": "A1", "values": [[1]], "value_input_option": "x"}),
    ("sheets_clear_values", {"spreadsheet": SID, "ranges": []}),
    ("sheets_batch_update", {"spreadsheet": SID, "requests": []}),
])
def test_option_validation(api, name, args):
    mcp, build = api
    with pytest.raises(ToolError):
        call(mcp, name, args)
    for method in ("batchGet", "update", "batchUpdate", "append", "batchClear"):
        getattr(values(build), method).assert_not_called()
    spreadsheets(build).batchUpdate.assert_not_called()


def test_update_values_body(api):
    mcp, build = api
    values(build).update.return_value.execute.return_value = {
        "spreadsheetId": SID, "updatedRange": "Sheet1!A1:B1", "updatedCells": 2}
    out = result(call(mcp, "sheets_update_values", {"spreadsheet": SID, "range": "Sheet1!A1",
                                             "values": [["=A2+B2", None]], "value_input_option": "RAW"}))
    assert out == {"updatedRange": "Sheet1!A1:B1", "updatedCells": 2}
    kwargs = values(build).update.call_args.kwargs
    assert kwargs["valueInputOption"] == "RAW" and kwargs["range"] == "Sheet1!A1"
    assert kwargs["body"]["values"] == [["=A2+B2", None]]


def test_update_formulas_uses_user_entered(api):
    mcp, build = api
    values(build).update.return_value.execute.return_value = {}
    call(mcp, "sheets_update_formulas", {"spreadsheet": SID, "range": "E4", "formulas": [["=B4*C4"]]})
    assert values(build).update.call_args.kwargs["valueInputOption"] == "USER_ENTERED"


def test_batch_update_values_body(api):
    mcp, build = api
    values(build).batchUpdate.return_value.execute.return_value = {
        "totalUpdatedCells": 3, "responses": [{"updatedRange": "A!A1"}, {"updatedRange": "B!A1:B1"}]}
    out = result(call(mcp, "sheets_batch_update_values", {"spreadsheet": SID, "data": [
        {"range": "A!A1", "values": [[1]]}, {"range": "B!A1", "values": [[2, 3]]}]}))
    assert out == {"totalUpdatedCells": 3, "updatedRanges": ["A!A1", "B!A1:B1"]}
    body = values(build).batchUpdate.call_args.kwargs["body"]
    assert body["valueInputOption"] == "USER_ENTERED" and [d["range"] for d in body["data"]] == ["A!A1", "B!A1"]


@pytest.mark.parametrize("insert_rows,option", [(True, "INSERT_ROWS"), (False, "OVERWRITE")])
def test_append_insert_mode(api, insert_rows, option):
    mcp, build = api
    values(build).append.return_value.execute.return_value = {
        "tableRange": "Log!A1:D9", "updates": {"updatedRange": "Log!A10:D10", "updatedRows": 1}}
    out = result(call(mcp, "sheets_append_values", {"spreadsheet": SID, "range": "Log!A:D",
                                             "values": [[1, 2, 3, 4]], "insert_rows": insert_rows}))
    assert out == {"updatedRange": "Log!A10:D10", "updatedRows": 1, "tableRange": "Log!A1:D9"}
    assert values(build).append.call_args.kwargs["insertDataOption"] == option


def test_clear_values(api):
    mcp, build = api
    values(build).batchClear.return_value.execute.return_value = {"clearedRanges": ["Sheet1!A1:B2"]}
    out = result(call(mcp, "sheets_clear_values", {"spreadsheet": SID, "ranges": ["A1:B2"]}))
    assert out == {"clearedRanges": ["Sheet1!A1:B2"]}
    assert values(build).batchClear.call_args.kwargs["body"] == {"ranges": ["A1:B2"]}


def test_update_spreadsheet_returns_replies(api):
    mcp, build = api
    spreadsheets(build).batchUpdate.return_value.execute.return_value = {
        "replies": [{"addSheet": {"properties": {"sheetId": 42}}}]}
    out = result(call(mcp, "sheets_batch_update", {"spreadsheet": URL, "requests": [{"addSheet": {}}]}))
    assert out == {"replies": [{"addSheet": {"properties": {"sheetId": 42}}}]}
    kwargs = spreadsheets(build).batchUpdate.call_args.kwargs
    assert kwargs["spreadsheetId"] == SID
    assert kwargs["body"] == {"requests": [{"addSheet": {}}], "includeSpreadsheetInResponse": False}


def test_insert_dimension_request_body(api):
    mcp, build = api
    spreadsheets(build).batchUpdate.return_value.execute.return_value = {"replies": [{}]}
    out = result(call(mcp, "sheets_insert_dimension", {"spreadsheet": SID, "sheet_id": 1001, "dimension": "COLUMNS",
                                                "start_index": 2, "end_index": 5,
                                                "inherit_from_before": True}))
    assert out["inserted"] == 3
    assert spreadsheets(build).batchUpdate.call_args.kwargs["body"] == {"requests": [{"insertDimension": {
        "range": {"sheetId": 1001, "dimension": "COLUMNS", "startIndex": 2, "endIndex": 5},
        "inheritFromBefore": True}}]}


@pytest.mark.parametrize("dimension,start,end", [("ROW", 0, 1), ("ROWS", 3, 3), ("ROWS", 5, 2),
                                                 ("COLUMNS", -1, 2)])
def test_insert_dimension_validation(api, dimension, start, end):
    mcp, build = api
    with pytest.raises(ToolError):
        call(mcp, "sheets_insert_dimension", {"spreadsheet": SID, "sheet_id": 0, "dimension": dimension,
                                       "start_index": start, "end_index": end})
    spreadsheets(build).batchUpdate.assert_not_called()


CREATED = {"spreadsheetId": "NEW123456789", "spreadsheetUrl": "https://docs.google.com/spreadsheets/d/NEW123456789",
           "sheets": [{"properties": {"sheetId": 0, "title": "Inputs"}},
                      {"properties": {"sheetId": 77, "title": "Model"}}]}


def test_create_spreadsheet_without_folder(api):
    mcp, build = api
    spreadsheets(build).create.return_value.execute.return_value = CREATED
    out = result(call(mcp, "sheets_create", {"title": "Plan", "sheet_titles": ["Inputs", "Model"]}))
    assert out == {"spreadsheetId": "NEW123456789", "spreadsheetUrl": CREATED["spreadsheetUrl"],
                   "sheets": [{"title": "Inputs", "sheetId": 0}, {"title": "Model", "sheetId": 77}]}
    assert spreadsheets(build).create.call_args.kwargs["body"] == {
        "properties": {"title": "Plan"},
        "sheets": [{"properties": {"title": "Inputs"}}, {"properties": {"title": "Model"}}]}
    assert [c.args[0] for c in build.call_args_list] == ["sheets"]
    build.return_value.files.assert_not_called()


def test_create_spreadsheet_moves_into_folder(api):
    mcp, build = api
    spreadsheets(build).create.return_value.execute.return_value = CREATED
    files = build.return_value.files.return_value
    files.get.return_value.execute.return_value = {"parents": ["root1"]}
    files.update.return_value.execute.return_value = {"id": "NEW123456789", "parents": ["FOLDER12345"],
                                                      "webViewLink": "https://link"}
    out = result(call(mcp, "sheets_create", {
        "title": "Plan", "parent_id": "https://drive.google.com/drive/folders/FOLDER12345"}))
    assert spreadsheets(build).create.call_args.kwargs["body"] == {"properties": {"title": "Plan"}}
    assert files.update.call_args.kwargs == {"fileId": "NEW123456789", "addParents": "FOLDER12345",
                                             "removeParents": "root1", "fields": "id,parents,webViewLink",
                                             "supportsAllDrives": True}
    assert files.get.call_args.kwargs["supportsAllDrives"] is True
    assert out["parents"] == ["FOLDER12345"] and out["webViewLink"] == "https://link"
    assert [c.args[0] for c in build.call_args_list] == ["sheets", "drive"]


TABS = {"sheets": [{"properties": {"sheetId": 0, "title": "Inputs"}},
                   {"properties": {"sheetId": 1001, "title": "P&L Model"}}]}


@pytest.mark.parametrize("a1,tab,grid", [
    ("'P&L Model'!B4:D10", "P&L Model",
     {"sheetId": 1001, "startRowIndex": 3, "endRowIndex": 10, "startColumnIndex": 1, "endColumnIndex": 4}),
    ("B4", "Inputs", {"sheetId": 0, "startRowIndex": 3, "endRowIndex": 4,
                      "startColumnIndex": 1, "endColumnIndex": 2}),
    ("P&L Model", "P&L Model", {"sheetId": 1001}),
    ("Inputs!A:C", "Inputs", {"sheetId": 0, "startColumnIndex": 0, "endColumnIndex": 3}),
])
def test_a1_to_grid_range_tool(api, a1, tab, grid):
    mcp, build = api
    spreadsheets(build).get.return_value.execute.return_value = TABS
    out = result(call(mcp, "sheets_a1_to_grid_range", {"spreadsheet": SID, "a1": a1}))
    assert out == {"tab": tab, "sheetId": grid["sheetId"], "gridRange": grid}


def test_a1_to_grid_range_unknown_tab(api):
    mcp, build = api
    spreadsheets(build).get.return_value.execute.return_value = TABS
    with pytest.raises(ToolError, match="Inputs, P&L Model"):
        call(mcp, "sheets_a1_to_grid_range", {"spreadsheet": SID, "a1": "Nope!A1"})
