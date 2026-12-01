"""Google Sheets tools: read and write cell values, run batchUpdate requests,
insert rows or columns, create spreadsheets, and convert A1 ranges to GridRanges."""

from ..context import resolve_file_id
from . import sheets_a1

DEFAULT_FIELDS = ("spreadsheetId,properties.title,properties.locale,properties.timeZone,"
                  "sheets.properties,spreadsheetUrl")
VALUE_RENDER = ("FORMATTED_VALUE", "UNFORMATTED_VALUE", "FORMULA")
MAJOR_DIMENSIONS = ("ROWS", "COLUMNS")
VALUE_INPUT = ("RAW", "USER_ENTERED")
DIMENSIONS = ("ROWS", "COLUMNS")


def _choice(name: str, value: str, allowed: tuple[str, ...]) -> str:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)}, got {value!r}")
    return value


def _rows(name: str, values) -> list[list]:
    if not isinstance(values, list) or not all(isinstance(r, list) for r in values):
        raise ValueError(f"{name} must be a list of rows, each a list of cell values")
    return values


def _update_summary(resp: dict) -> dict:
    keys = ("updatedRange", "updatedRows", "updatedColumns", "updatedCells")
    return {k: resp[k] for k in keys if k in resp}


def register(mcp, ctx):
    def sheets(account):
        return ctx.service(account, "sheets").spreadsheets()

    def write_values(spreadsheet, range, values, value_input_option, account):
        resp = sheets(account).values().update(
            spreadsheetId=resolve_file_id(spreadsheet), range=range,
            valueInputOption=_choice("value_input_option", value_input_option, VALUE_INPUT),
            body={"range": range, "majorDimension": "ROWS", "values": values},
        ).execute()
        return _update_summary(resp)

    @ctx.tool(mcp)
    def sheets_get(spreadsheet: str, fields: list[str] | None = None,
                        ranges: list[str] | None = None, include_grid_data: bool = False,
                        account: str | None = None) -> dict:
        """Read a spreadsheet's metadata: title, locale, time zone, URL and every tab's properties.

        `spreadsheet` is a spreadsheet ID or a docs.google.com/spreadsheets URL.
        By default this returns spreadsheetId, properties.title, properties.locale,
        properties.timeZone, sheets.properties and spreadsheetUrl. Pass `fields` as a
        list of field paths (for example ["sheets.properties.title",
        "sheets.conditionalFormats", "namedRanges"]) to choose other parts.

        Each tab's numeric `sheetId` is at sheets.properties.sheetId. It is a
        stable ID that GridRanges and batchUpdate requests need. It is not the
        tab's position, which is sheets.properties.index.

        Never set `include_grid_data` without tight `ranges` (A1, like
        "'P&L Model'!A1:F20"), because grid data returns every cell's value and
        formatting and gets very large. This tool refuses grid data with no
        ranges. Use sheets_get_values to read plain cell values.

        `account` is a label or email from accounts_list.
        """
        if include_grid_data and not ranges:
            raise ValueError("include_grid_data needs tight ranges, like ['Sheet1!A1:F20']")
        if fields:
            mask = ",".join(f.strip() for f in fields if f.strip())
        else:
            mask = DEFAULT_FIELDS + (",sheets.data" if include_grid_data else "")
        kwargs = {"spreadsheetId": resolve_file_id(spreadsheet), "fields": mask,
                  "includeGridData": include_grid_data}
        if ranges:
            kwargs["ranges"] = ranges
        return sheets(account).get(**kwargs).execute()

    @ctx.tool(mcp)
    def sheets_get_values(spreadsheet: str, ranges: list[str], value_render: str = "FORMATTED_VALUE",
                   major_dimension: str = "ROWS", account: str | None = None) -> list[dict]:
        """Read Google Sheets cell values from one or more ranges in a single call.

        `spreadsheet` is a spreadsheet ID or URL. Write each range in A1 notation
        with the tab name, and quote the tab name when it has spaces or symbols:
        "'P&L Model'!B4:D10", "Sheet1!A:C", "Data!3:5". A range with no tab name
        reads the first tab.

        `value_render` is FORMATTED_VALUE (what the cell shows, like "$1,200.00"),
        UNFORMATTED_VALUE (the raw number, like 1200), or FORMULA (the formula
        text, like "=SUM(B2:B9)", and plain values for cells without one).
        Dates come back as formatted strings. `major_dimension` is ROWS (a list
        of rows) or COLUMNS (a list of columns).

        Returns a list of {range, values}, one per requested range, in order.
        `values` is [] for an empty range. Trailing empty cells and rows are left
        out, so rows can be shorter than the range.

        `account` is a label or email from accounts_list.
        """
        if not ranges:
            raise ValueError("ranges must list at least one A1 range")
        resp = sheets(account).values().batchGet(
            spreadsheetId=resolve_file_id(spreadsheet), ranges=ranges,
            valueRenderOption=_choice("value_render", value_render, VALUE_RENDER),
            majorDimension=_choice("major_dimension", major_dimension, MAJOR_DIMENSIONS),
            dateTimeRenderOption="FORMATTED_STRING",
        ).execute()
        return [{"range": vr.get("range"), "values": vr.get("values", [])}
                for vr in resp.get("valueRanges", [])]

    @ctx.tool(mcp, writes=True)
    def sheets_update_values(spreadsheet: str, range: str, values: list[list],
                      value_input_option: str = "USER_ENTERED", account: str | None = None) -> dict:
        """Write a block of Google Sheets cell values, row by row, starting at the range's top-left cell.

        `spreadsheet` is a spreadsheet ID or URL. `range` is A1 with the tab name,
        like "'P&L Model'!B4:D10" or just its top-left cell "'P&L Model'!B4".
        `values` is a list of rows, each a list of cell values.

        With USER_ENTERED (the default) Sheets parses each value as if typed in
        the Sheets UI: "=A1+B1" becomes a formula, "0.25" a number, "3/14/2026" a
        date, and "00123" the number 123. With RAW every value is stored exactly
        as given, so "=A1+B1" stays text.

        A null (None) cell value leaves that cell unchanged. An empty string ""
        clears the cell. Use sheets_clear_values to empty whole ranges.

        Returns updatedRange, updatedRows, updatedColumns and updatedCells.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        return write_values(spreadsheet, range, _rows("values", values), value_input_option, account)

    @ctx.tool(mcp, writes=True)
    def sheets_update_formulas(spreadsheet: str, range: str, formulas: list[list],
                        account: str | None = None) -> dict:
        """Write a table of Google Sheets formulas, row by row, starting at the range's top-left cell.

        `spreadsheet` is a spreadsheet ID or URL. `range` is A1 with the tab name;
        its top-left cell is enough, like "'P&L Model'!E4". `formulas` is a list
        of rows, like [["=B4*C4", "=D4/$D$20"], ["=B5*C5", "=D5/$D$20"]]. Each
        string is entered as if typed in Sheets, so a value without "=" is
        stored as a number, date or text. A null (None) cell leaves that cell
        unchanged. Relative references do not shift between cells, so write
        each row's references explicitly.

        This is sheets_update_values with USER_ENTERED. Returns updatedRange and counts.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        return write_values(spreadsheet, range, _rows("formulas", formulas), "USER_ENTERED", account)

    @ctx.tool(mcp, writes=True)
    def sheets_batch_update_values(spreadsheet: str, data: list[dict],
                            value_input_option: str = "USER_ENTERED",
                            account: str | None = None) -> dict:
        """Write Google Sheets cell values to several ranges in one call.

        `spreadsheet` is a spreadsheet ID or URL. `data` is a list of
        {"range": "<A1 with tab name>", "values": [[...], ...]}. Each block is
        written from its range's top-left cell. `value_input_option` is
        USER_ENTERED (parse like typing in Sheets) or RAW (store exactly), as in
        sheets_update_values. A null cell leaves that cell unchanged.

        Returns totalUpdatedCells and the updatedRange of each block.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        if not data:
            raise ValueError("data must list at least one {range, values} block")
        body_data = []
        for i, item in enumerate(data):
            if not isinstance(item, dict) or "range" not in item or "values" not in item:
                raise ValueError(f"data[{i}] must be a dict with 'range' and 'values'")
            body_data.append({"range": item["range"], "majorDimension": "ROWS",
                              "values": _rows(f"data[{i}].values", item["values"])})
        resp = sheets(account).values().batchUpdate(
            spreadsheetId=resolve_file_id(spreadsheet),
            body={"valueInputOption": _choice("value_input_option", value_input_option, VALUE_INPUT),
                  "data": body_data},
        ).execute()
        return {"totalUpdatedCells": resp.get("totalUpdatedCells", 0),
                "updatedRanges": [r.get("updatedRange") for r in resp.get("responses", [])]}

    @ctx.tool(mcp, writes=True)
    def sheets_append_values(spreadsheet: str, range: str, values: list[list],
                      value_input_option: str = "USER_ENTERED", insert_rows: bool = True,
                      account: str | None = None) -> dict:
        """Append rows to a Google Sheets table, after the last row of the table found in `range`.

        `spreadsheet` is a spreadsheet ID or URL. `range` names the table, like
        "Log!A:D" or "Log!A1". Sheets finds the table there and writes `values`
        (a list of rows) below its last row, starting in the table's first column.

        With `insert_rows` true (INSERT_ROWS), Sheets inserts new rows for the
        data, so content below the table moves down. With false (OVERWRITE),
        Sheets writes into the existing rows below the table and replaces what
        is there. `value_input_option` is USER_ENTERED or RAW, as in sheets_update_values.

        Returns updatedRange (where the rows went), tableRange, and counts.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        resp = sheets(account).values().append(
            spreadsheetId=resolve_file_id(spreadsheet), range=range,
            valueInputOption=_choice("value_input_option", value_input_option, VALUE_INPUT),
            insertDataOption="INSERT_ROWS" if insert_rows else "OVERWRITE",
            body={"majorDimension": "ROWS", "values": _rows("values", values)},
        ).execute()
        return {**_update_summary(resp.get("updates", {})), "tableRange": resp.get("tableRange")}

    @ctx.tool(mcp, writes=True)
    def sheets_clear_values(spreadsheet: str, ranges: list[str], account: str | None = None) -> dict:
        """Clear the cell values in one or more Google Sheets ranges. Formatting and validation stay.

        `spreadsheet` is a spreadsheet ID or URL. `ranges` are A1 ranges with tab
        names, like ["'P&L Model'!B4:D10", "Log!A2:D"]. Returns clearedRanges.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        if not ranges:
            raise ValueError("ranges must list at least one A1 range")
        resp = sheets(account).values().batchClear(
            spreadsheetId=resolve_file_id(spreadsheet), body={"ranges": ranges},
        ).execute()
        return {"clearedRanges": resp.get("clearedRanges", [])}

    @ctx.tool(mcp, writes=True)
    def sheets_batch_update(spreadsheet: str, requests: list[dict],
                           include_spreadsheet_in_response: bool = False,
                           account: str | None = None) -> dict:
        """Run raw Sheets batchUpdate requests for structure and formatting.

        `spreadsheet` is a spreadsheet ID or URL. `requests` is a list of Sheets
        API Request objects. Sheets applies them in order, all or none.
        Common requests:
        - addSheet, deleteSheet, duplicateSheet
        - updateSheetProperties (rename, move, hide, freeze rows), with a `fields` mask
        - repeatCell (apply one format to a range), updateCells
        - mergeCells, unmergeCells, updateBorders
        - autoResizeDimensions, updateDimensionProperties (row height, column width, hide)
        - addConditionalFormatRule, setDataValidation
        - addChart, addNamedRange, sortRange, setBasicFilter, addProtectedRange
        - findReplace

        A GridRange uses the tab's numeric sheetId (from sheets_get at
        sheets.properties.sheetId, not the tab's position) and 0-based indexes
        whose end index is exclusive. B4:D10 on tab 1001 is {"sheetId": 1001,
        "startRowIndex": 3, "endRowIndex": 10, "startColumnIndex": 1,
        "endColumnIndex": 4}. The sheets_a1_to_grid_range tool does this arithmetic.

        A `fields` mask lists comma-separated full paths with no parentheses,
        like "userEnteredFormat.textFormat.bold,userEnteredFormat.backgroundColor".
        Only the fields named in the mask change. "*" changes every field and
        resets the ones you leave out.

        Example, bold header row on tab 0:
        [{"repeatCell": {"range": {"sheetId": 0, "startRowIndex": 0, "endRowIndex": 1},
          "cell": {"userEnteredFormat": {"textFormat": {"bold": true}}},
          "fields": "userEnteredFormat.textFormat.bold"}}]

        Returns replies, one per request (addSheet replies carry the new sheetId).
        Set `include_spreadsheet_in_response` to also get the updated spreadsheet.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        if not requests:
            raise ValueError("requests must list at least one Sheets API request")
        resp = sheets(account).batchUpdate(
            spreadsheetId=resolve_file_id(spreadsheet),
            body={"requests": requests,
                  "includeSpreadsheetInResponse": include_spreadsheet_in_response},
        ).execute()
        out = {"replies": resp.get("replies", [])}
        if include_spreadsheet_in_response:
            out["updatedSpreadsheet"] = resp.get("updatedSpreadsheet")
        return out

    @ctx.tool(mcp, writes=True)
    def sheets_insert_dimension(spreadsheet: str, sheet_id: int, dimension: str, start_index: int,
                         end_index: int, inherit_from_before: bool = False,
                         account: str | None = None) -> dict:
        """Insert empty rows or columns into one tab of a Google Sheets spreadsheet.

        `spreadsheet` is a spreadsheet ID or URL. `sheet_id` is the tab's numeric
        sheetId from sheets_get (sheets.properties.sheetId), not its
        position. `dimension` is ROWS or COLUMNS. `start_index` and `end_index`
        are 0-based and the end is exclusive, so inserting two rows above row 5
        is start_index=4, end_index=6. `inherit_from_before` copies formatting
        from the row or column before the insert instead of the one after.

        Existing formulas and data below or to the right shift automatically.
        Re-read the range with sheets_get_values before writing below the insert.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        _choice("dimension", dimension, DIMENSIONS)
        if start_index < 0 or start_index >= end_index:
            raise ValueError("start_index must be 0 or more and less than end_index")
        request = {"insertDimension": {
            "range": {"sheetId": sheet_id, "dimension": dimension,
                      "startIndex": start_index, "endIndex": end_index},
            "inheritFromBefore": inherit_from_before,
        }}
        sheets(account).batchUpdate(
            spreadsheetId=resolve_file_id(spreadsheet), body={"requests": [request]},
        ).execute()
        return {"inserted": end_index - start_index, "dimension": dimension,
                "sheetId": sheet_id, "startIndex": start_index, "endIndex": end_index}

    @ctx.tool(mcp, writes=True)
    def sheets_create(title: str, sheet_titles: list[str] | None = None,
                           parent_id: str | None = None, account: str | None = None) -> dict:
        """Create a new spreadsheet, optionally with named tabs, in a Drive folder.

        `sheet_titles` names the tabs in order (default: one tab named by Sheets'
        locale, like "Sheet1"). `parent_id` is a Drive folder ID or URL to move
        the new spreadsheet into. Without it, the file goes in My Drive.

        Returns spreadsheetId, spreadsheetUrl and sheets, a list of {title, sheetId}.
        `account` is a label or email from accounts_list and must not be read-only.
        """
        body = {"properties": {"title": title}}
        if sheet_titles:
            body["sheets"] = [{"properties": {"title": t}} for t in sheet_titles]
        folder = resolve_file_id(parent_id) if parent_id else None
        created = sheets(account).create(
            body=body,
            fields="spreadsheetId,spreadsheetUrl,sheets.properties.sheetId,sheets.properties.title",
        ).execute()
        sid = created["spreadsheetId"]
        out = {"spreadsheetId": sid, "spreadsheetUrl": created.get("spreadsheetUrl"),
               "sheets": [{"title": s["properties"].get("title"), "sheetId": s["properties"].get("sheetId")}
                          for s in created.get("sheets", [])]}
        if folder:
            files = ctx.service(account, "drive").files()
            parents = files.get(fileId=sid, fields="parents", supportsAllDrives=True).execute().get("parents", [])
            moved = files.update(fileId=sid, addParents=folder, removeParents=",".join(parents),
                                 fields="id,parents,webViewLink", supportsAllDrives=True).execute()
            out["parents"] = moved.get("parents", [folder])
            out["webViewLink"] = moved.get("webViewLink")
        return out

    @ctx.tool(mcp)
    def sheets_a1_to_grid_range(spreadsheet: str, a1: str, account: str | None = None) -> dict:
        """Convert a Google Sheets A1 range to the GridRange that sheets_batch_update requests need.

        `spreadsheet` is a spreadsheet ID or URL. `a1` is like "'P&L Model'!B4:D10",
        "Data!A:C", "Data!3:5" or "B4". The tool looks up the tab's numeric
        sheetId from the tab name, or uses the first tab when `a1` has none.
        A bare tab name returns the whole tab.

        Returns {tab, sheetId, gridRange}, where gridRange has 0-based indexes
        with exclusive ends, ready to paste into a request's "range".
        `account` is a label or email from accounts_list.
        """
        meta = sheets(account).get(
            spreadsheetId=resolve_file_id(spreadsheet),
            fields="sheets.properties.sheetId,sheets.properties.title",
        ).execute()
        tabs = [s["properties"] for s in meta.get("sheets", [])]
        if not tabs:
            raise ValueError("The spreadsheet has no tabs")
        tab, rng = sheets_a1.split_tab(a1)
        if tab is None and any(t["title"] == rng.strip() for t in tabs):
            tab, rng = rng.strip(), ""
        if tab is None:
            props = tabs[0]
        else:
            props = next((t for t in tabs if t["title"] == tab), None)
            if props is None:
                raise ValueError(f"No tab named {tab!r}. Tabs: {', '.join(t['title'] for t in tabs)}")
        grid = {"sheetId": props["sheetId"], **sheets_a1.parse_range(rng)}
        return {"tab": props["title"], "sheetId": props["sheetId"], "gridRange": grid}
