import pytest

from gworkspace_mcp.tools.sheets_a1 import (a1_to_grid_range, column_to_index, grid_range_to_a1,
                                            index_to_column, split_tab)


@pytest.mark.parametrize("letters,index", [("A", 0), ("Z", 25), ("AA", 26), ("AZ", 51),
                                           ("BA", 52), ("ZZ", 701), ("AAA", 702)])
def test_column_round_trip(letters, index):
    assert column_to_index(letters) == index
    assert index_to_column(index) == letters


@pytest.mark.parametrize("a1,expected", [
    ("B4:D10", {"startRowIndex": 3, "endRowIndex": 10, "startColumnIndex": 1, "endColumnIndex": 4}),
    ("B4", {"startRowIndex": 3, "endRowIndex": 4, "startColumnIndex": 1, "endColumnIndex": 2}),
    ("A:C", {"startColumnIndex": 0, "endColumnIndex": 3}),
    ("3:5", {"startRowIndex": 2, "endRowIndex": 5}),
    ("B4:D", {"startRowIndex": 3, "startColumnIndex": 1, "endColumnIndex": 4}),
    ("$B$4:$D$10", {"startRowIndex": 3, "endRowIndex": 10, "startColumnIndex": 1, "endColumnIndex": 4}),
    ("D10:B4", {"startRowIndex": 3, "endRowIndex": 10, "startColumnIndex": 1, "endColumnIndex": 4}),
    ("b4:d10", {"startRowIndex": 3, "endRowIndex": 10, "startColumnIndex": 1, "endColumnIndex": 4}),
    ("AA1", {"startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 26, "endColumnIndex": 27}),
])
def test_a1_to_grid_range(a1, expected):
    assert a1_to_grid_range(a1, 1001) == {"sheetId": 1001, **expected}


@pytest.mark.parametrize("a1", ["'P&L Model'!B4:D10", "Sheet1!B4:D10", "'It''s'!B4:D10",
                                "'A!B'!B4:D10", " Sheet1!B4:D10 "])
def test_tab_name_is_stripped(a1):
    assert a1_to_grid_range(a1, 7) == {"sheetId": 7, "startRowIndex": 3, "endRowIndex": 10,
                                       "startColumnIndex": 1, "endColumnIndex": 4}


def test_split_tab_unescapes_quotes():
    assert split_tab("'It''s'!A1") == ("It's", "A1")
    assert split_tab("'A!B'!A1") == ("A!B", "A1")
    assert split_tab("A1") == (None, "A1")


def test_whole_tab_forms():
    assert a1_to_grid_range("'P&L Model'", 5) == {"sheetId": 5}
    assert a1_to_grid_range("Sheet1!", 5) == {"sheetId": 5}
    assert a1_to_grid_range("Summary", 5) == {"sheetId": 5}


@pytest.mark.parametrize("a1", ["Sheet1!A", "Sheet1!3", "Sheet1!A0", "Sheet1!3:C5",
                                "Sheet1!A:C10", "Sheet1!B4:??", "'Unclosed!A1", "'Tab'x!A1"])
def test_bad_ranges_raise(a1):
    with pytest.raises(ValueError):
        a1_to_grid_range(a1, 1)


@pytest.mark.parametrize("grid,tab,expected", [
    ({"startRowIndex": 3, "endRowIndex": 10, "startColumnIndex": 1, "endColumnIndex": 4},
     "P&L Model", "'P&L Model'!B4:D10"),
    ({"startRowIndex": 3, "endRowIndex": 4, "startColumnIndex": 1, "endColumnIndex": 2}, "Sheet1", "Sheet1!B4"),
    ({"startColumnIndex": 0, "endColumnIndex": 3}, "Data", "Data!A:C"),
    ({"startRowIndex": 2, "endRowIndex": 5}, "Data", "Data!3:5"),
    ({"startRowIndex": 3, "startColumnIndex": 1, "endColumnIndex": 4}, "Data", "Data!B4:D"),
    ({"endRowIndex": 2, "endColumnIndex": 2}, "Data", "Data!A1:B2"),
    ({}, "Data", "Data"),
    ({}, "It's", "'It''s'"),
    ({}, "A1", "'A1'"),
])
def test_grid_range_to_a1(grid, tab, expected):
    assert grid_range_to_a1({"sheetId": 9, **grid}, tab) == expected


@pytest.mark.parametrize("a1", ["B4:D10", "B4", "A:C", "3:5", "B4:D", "AA10:AB12"])
def test_round_trip(a1):
    assert grid_range_to_a1(a1_to_grid_range(a1, 0), "Tab") == f"Tab!{a1}"


@pytest.mark.parametrize("grid", [
    {"startColumnIndex": 1},
    {"startRowIndex": 3},
    {"startRowIndex": 3, "endRowIndex": 3, "startColumnIndex": 0, "endColumnIndex": 1},
])
def test_grid_range_to_a1_rejects_unexpressible(grid):
    with pytest.raises(ValueError):
        grid_range_to_a1(grid, "Tab")
