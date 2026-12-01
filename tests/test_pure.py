import pytest

from gworkspace_mcp.auth import parse_pasted_redirect
from gworkspace_mcp.config import ConfigError, Store, validate_label
from gworkspace_mcp.context import resolve_file_id
from gworkspace_mcp.tools.drive import escape_query

DOC_ID = "1AbC-dEf_GhIjKlMnOpQrStUvWxYz0123456789"


@pytest.mark.parametrize("value", [
    DOC_ID,
    f"  {DOC_ID}  ",
    f"https://docs.google.com/document/d/{DOC_ID}/edit",
    f"https://docs.google.com/document/d/{DOC_ID}/edit?tab=t.0#heading=h.x",
    f"https://docs.google.com/document/u/1/d/{DOC_ID}/view",
    f"docs.google.com/document/d/{DOC_ID}",
    f"https://docs.google.com/spreadsheets/d/{DOC_ID}/edit#gid=0",
    f"https://docs.google.com/presentation/d/{DOC_ID}/edit#slide=id.p",
    f"https://drive.google.com/file/d/{DOC_ID}/view?usp=sharing",
    f"https://drive.google.com/drive/folders/{DOC_ID}",
    f"https://drive.google.com/drive/u/0/folders/{DOC_ID}?usp=sharing",
    f"https://drive.google.com/open?id={DOC_ID}",
    f"https://drive.google.com/uc?export=download&id={DOC_ID}",
])
def test_resolve_file_id(value):
    assert resolve_file_id(value) == DOC_ID


@pytest.mark.parametrize("value", ["", "short", "https://example.com/foo bar", "https://drive.google.com/open?id=x"])
def test_resolve_file_id_rejects(value):
    with pytest.raises(ValueError):
        resolve_file_id(value)


def test_paste_full_url():
    url = "http://localhost:8765/?state=abc&code=4/0Abc-xyz&scope=openid%20email"
    assert parse_pasted_redirect(url, "abc") == "4/0Abc-xyz"


def test_paste_bare_code():
    assert parse_pasted_redirect("  4/0Abc-xyz\n", "abc") == "4/0Abc-xyz"


def test_paste_query_string_only():
    assert parse_pasted_redirect("?state=abc&code=C1", "abc") == "C1"


@pytest.mark.parametrize("pasted", ["localhost:8765/?state=abc&code=C1", "localhost:8765?state=abc&code=C1",
                                    "  localhost:8765/?code=C1&state=abc&scope=x  "])
def test_paste_url_without_scheme(pasted):
    assert parse_pasted_redirect(pasted, "abc") == "C1"


def test_paste_url_without_scheme_still_checks_state():
    with pytest.raises(ValueError, match="state"):
        parse_pasted_redirect("localhost:8765/?state=evil&code=C1", "abc")


def test_paste_state_mismatch():
    with pytest.raises(ValueError, match="state"):
        parse_pasted_redirect("http://localhost:8765/?state=evil&code=C1", "abc")


def test_paste_error_and_missing_code():
    with pytest.raises(ValueError, match="access_denied"):
        parse_pasted_redirect("http://localhost:8765/?error=access_denied&state=abc", "abc")
    with pytest.raises(ValueError, match="no code"):
        parse_pasted_redirect("http://localhost:8765/?state=abc", "abc")
    with pytest.raises(ValueError):
        parse_pasted_redirect("   ", "abc")


def test_escape_query():
    assert escape_query("it's") == "it\\'s"
    assert escape_query("a\\b") == "a\\\\b"
    assert escape_query("\\'") == "\\\\\\'"


@pytest.mark.parametrize("label", ["llc", "personal", "a", "work_2", "x-y", "a" * 32])
def test_valid_labels(label):
    assert validate_label(label) == label


@pytest.mark.parametrize("label", ["", "LLC", "-x", "_x", "a b", "a/b", "../x", "a" * 33])
def test_invalid_labels(label):
    with pytest.raises(ConfigError):
        validate_label(label)


def test_home_resolution(tmp_path):
    assert Store(env={"GWORKSPACE_MCP_HOME": str(tmp_path)}).home == tmp_path
    assert Store(env={"XDG_CONFIG_HOME": str(tmp_path)}).home == tmp_path / "gworkspace-mcp"
    s = Store(env={"HOME": str(tmp_path), "GWORKSPACE_MCP_CLIENT_SECRET": "~/secret.json"})
    assert s.home.name == "gworkspace-mcp" and s.home.parent.name == ".config"
    assert str(s.client_secret).endswith("/secret.json") and "~" not in str(s.client_secret)
    assert Store(env={"GWORKSPACE_MCP_HOME": str(tmp_path)}).client_secret == tmp_path / "client_secret.json"
