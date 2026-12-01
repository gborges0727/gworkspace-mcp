"""Pure conversions between A1 notation and Sheets API GridRange dicts.

A GridRange uses a numeric ``sheetId`` and 0-based indexes whose end is
exclusive, so ``B4:D10`` is rows 3..10 and columns 1..4. A missing index means
the range is unbounded on that side.
"""

import re

_CELL = re.compile(r"^\$?([A-Za-z]*)\$?(\d*)$")
_PLAIN_TAB = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def column_to_index(letters: str) -> int:
    """Return the 0-based index of a column name: A is 0, Z is 25, AA is 26."""
    n = 0
    for ch in letters.upper():
        n = n * 26 + (ord(ch) - ord("A") + 1)
    return n - 1


def index_to_column(index: int) -> str:
    """Return the column name for a 0-based index: 0 is A, 26 is AA."""
    if index < 0:
        raise ValueError(f"Column index must be 0 or more, got {index}")
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(ord("A") + rem) + letters
    return letters


def split_tab(a1: str) -> tuple[str | None, str]:
    """Split ``'Tab Name'!B4:D10`` into the tab name and the range part.

    Returns ``(None, a1)`` when there is no ``!``. A quoted name may contain
    ``''`` for a literal single quote.
    """
    a1 = a1.strip()
    if a1.startswith("'"):
        i, name = 1, []
        while i < len(a1):
            if a1[i] == "'":
                if a1[i + 1:i + 2] == "'":
                    name.append("'")
                    i += 2
                    continue
                rest = a1[i + 1:]
                if rest and not rest.startswith("!"):
                    raise ValueError(f"Expected '!' after the quoted tab name in {a1!r}")
                return "".join(name), rest[1:].strip()
            name.append(a1[i])
            i += 1
        raise ValueError(f"Unclosed quote in tab name: {a1!r}")
    if "!" in a1:
        tab, rest = a1.rsplit("!", 1)
        return tab.strip(), rest.strip()
    return None, a1


def _endpoint(part: str) -> tuple[int | None, int | None]:
    """Parse ``B4``, ``B`` or ``4`` into (0-based column, 1-based row)."""
    m = _CELL.match(part.strip())
    if not m or not (m.group(1) or m.group(2)):
        raise ValueError(f"Not an A1 cell, column or row: {part!r}")
    col = column_to_index(m.group(1)) if m.group(1) else None
    row = int(m.group(2)) if m.group(2) else None
    if row == 0:
        raise ValueError(f"Row numbers start at 1: {part!r}")
    return col, row


def parse_range(rng: str) -> dict:
    """Return the GridRange index fields for a range part with no tab name.

    Handles ``B4``, ``B4:D10``, ``A:C``, ``3:5`` and open-ended ``B4:D``.
    An empty string means the whole tab and returns ``{}``.
    """
    rng = rng.strip()
    if not rng:
        return {}
    if ":" not in rng:
        col, row = _endpoint(rng)
        if col is None or row is None:
            raise ValueError(f"A single column or row needs a colon, like A:A or 3:3: {rng!r}")
        return {"startRowIndex": row - 1, "endRowIndex": row,
                "startColumnIndex": col, "endColumnIndex": col + 1}
    left, right = rng.split(":", 1)
    c1, r1 = _endpoint(left)
    c2, r2 = _endpoint(right)
    if (c1 is None) != (c2 is None) and c1 is None:
        raise ValueError(f"Range mixes a row with a column: {rng!r}")
    if r1 is None and r2 is not None:
        raise ValueError(f"Range mixes a column with a row: {rng!r}")
    grid = {}
    if c1 is not None:
        lo, hi = (c1, c2) if c2 is None or c1 <= c2 else (c2, c1)
        grid["startColumnIndex"] = lo
        if hi is not None:
            grid["endColumnIndex"] = hi + 1
    if r1 is not None:
        lo, hi = (r1, r2) if r2 is None or r1 <= r2 else (r2, r1)
        grid["startRowIndex"] = lo - 1
        if hi is not None:
            grid["endRowIndex"] = hi
    return grid


def a1_to_grid_range(a1: str, sheet_id: int) -> dict:
    """Convert A1 notation to a GridRange on ``sheet_id``.

    A leading tab name, quoted or not, is stripped. A string without ``!``
    that does not parse as a range is taken as a tab name and returns the
    whole tab, ``{"sheetId": sheet_id}``.
    """
    tab, rng = split_tab(a1)
    if tab is None:
        try:
            return {"sheetId": sheet_id, **parse_range(rng)}
        except ValueError:
            return {"sheetId": sheet_id}
    return {"sheetId": sheet_id, **parse_range(rng)}


def quote_tab(title: str) -> str:
    """Quote a tab name for A1 notation when it is not a plain identifier."""
    if _PLAIN_TAB.match(title) and not re.match(r"^[A-Za-z]{1,3}\d+$", title):
        return title
    return "'" + title.replace("'", "''") + "'"


def grid_range_to_a1(grid: dict, tab_title: str) -> str:
    """Convert a GridRange to A1 notation prefixed with ``tab_title``.

    ``{sheetId, startRowIndex: 3, endRowIndex: 10, startColumnIndex: 1,
    endColumnIndex: 4}`` on tab "P&L Model" becomes ``'P&L Model'!B4:D10``.
    """
    sr, er = grid.get("startRowIndex"), grid.get("endRowIndex")
    sc, ec = grid.get("startColumnIndex"), grid.get("endColumnIndex")
    tab = quote_tab(tab_title)
    has_rows = sr is not None or er is not None
    has_cols = sc is not None or ec is not None
    if not has_rows and not has_cols:
        return tab
    if has_cols and ec is None:
        raise ValueError("A1 notation cannot express a range with no end column")
    if has_rows and er is None and not has_cols:
        raise ValueError("A1 notation cannot express whole rows with no end row")
    sc = sc or 0
    sr = sr or 0
    for lo, hi, what in ((sc, ec, "column"), (sr, er, "row")):
        if hi is not None and hi <= lo:
            raise ValueError(f"End {what} index must be greater than the start index")
    if not has_rows:
        return f"{tab}!{index_to_column(sc)}:{index_to_column(ec - 1)}"
    if not has_cols:
        return f"{tab}!{sr + 1}:{er}"
    start = f"{index_to_column(sc)}{sr + 1}"
    if er is None:
        return f"{tab}!{start}:{index_to_column(ec - 1)}"
    if ec == sc + 1 and er == sr + 1:
        return f"{tab}!{start}"
    return f"{tab}!{start}:{index_to_column(ec - 1)}{er}"
