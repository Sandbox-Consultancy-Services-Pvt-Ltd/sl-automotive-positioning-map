from mi import cli
from mi.envfile import load_env_file, parse_env


def test_parse_handles_bom_quotes_export_spaces_comments_crlf():
    text = '﻿# c\r\nexport A = "quoted value"\r\nB=\'single\'\r\nC=plain # trailing note\r\nD=\r\n  E = spaced  \r\nnot a line\r\n'
    assert parse_env(text) == {"A": "quoted value", "B": "single", "C": "plain", "D": "", "E": "spaced"}


def test_nonempty_shell_value_wins_but_empty_one_is_filled(tmp_path):
    f = tmp_path / ".env"
    f.write_text("TAVILY_API_KEY=from-file\nOTHER=file\nEMPTY_IN_FILE=\n", encoding="utf-8")
    env = {"TAVILY_API_KEY": "", "OTHER": "shell"}                  # empty -> filled; non-empty -> kept
    st = load_env_file(f, env)
    assert env["TAVILY_API_KEY"] == "from-file" and env["OTHER"] == "shell" and "EMPTY_IN_FILE" not in env
    assert st == {"found": True, "set": ["OTHER", "TAVILY_API_KEY"], "empty": ["EMPTY_IN_FILE"]}


def test_bom_file_still_defines_the_first_variable(tmp_path):
    f = tmp_path / ".env"
    f.write_bytes(b"\xef\xbb\xbfTAVILY_API_KEY=abc\r\n")
    env = {}
    load_env_file(f, env)
    assert env == {"TAVILY_API_KEY": "abc"}                           # the old loader produced the name '﻿TAVILY_API_KEY'


def test_missing_file_reports_not_found(tmp_path):
    assert load_env_file(tmp_path / "nope", {}) == {"found": False, "set": [], "empty": []}


def test_status_line_says_where_it_looked_and_never_prints_a_key(monkeypatch):
    monkeypatch.setitem(cli.ENV_STATUS, "found", True)
    monkeypatch.setitem(cli.ENV_STATUS, "empty", ["TAVILY_API_KEY"])
    assert "has no value" in cli.tavily_status(False) and ".env" in cli.tavily_status(False)
    monkeypatch.setitem(cli.ENV_STATUS, "found", False)
    assert "does not exist" in cli.tavily_status(False)
    monkeypatch.setitem(cli.ENV_STATUS, "found", True)
    monkeypatch.setitem(cli.ENV_STATUS, "empty", [])
    assert "no TAVILY_API_KEY line" in cli.tavily_status(False)
    assert cli.tavily_status(True).startswith("Tavily: API key found") and "tvly" not in cli.tavily_status(True)
