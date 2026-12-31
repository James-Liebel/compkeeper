"""The one-time star tip after the first successful ck init."""

import json

import pytest

from compkeeper import cli
from compkeeper.adapter import FakeAdapter
from compkeeper.cli import STAR_TIP, main


@pytest.fixture
def tty(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("CK_NO_TIPS", raising=False)
    monkeypatch.setattr(cli, "_stdout_is_tty", lambda: True)


def init(tmp_path, name, *flags):
    d = tmp_path / name
    d.mkdir()
    return main([*flags, "init", "example-comp", "--dir", str(d)], adapter=FakeAdapter())


def test_shown_once_on_a_terminal_and_not_again(tmp_path, capsys, tty):
    assert init(tmp_path, "a") == 0
    assert capsys.readouterr().out.count(STAR_TIP) == 1
    assert init(tmp_path, "b") == 0
    assert STAR_TIP not in capsys.readouterr().out


def test_not_shown_with_json_or_when_output_is_not_a_terminal(tmp_path, capsys, tty, monkeypatch):
    assert init(tmp_path, "a", "--json") == 0
    out = capsys.readouterr().out
    assert STAR_TIP not in out and json.loads(out)["ok"]
    monkeypatch.setattr(cli, "_stdout_is_tty", lambda: False)
    assert init(tmp_path, "b") == 0
    assert STAR_TIP not in capsys.readouterr().out
    monkeypatch.setattr(cli, "_stdout_is_tty", lambda: True)
    assert init(tmp_path, "c") == 0  # skipped runs did not use up the one showing
    assert STAR_TIP in capsys.readouterr().out


@pytest.mark.parametrize(("var", "value"), [("CK_NO_TIPS", "1"), ("CI", "true")])
def test_not_shown_with_opt_out_or_ci(var, value, tmp_path, capsys, tty, monkeypatch):
    monkeypatch.setenv(var, value)
    assert init(tmp_path, "a") == 0
    assert STAR_TIP not in capsys.readouterr().out


def test_never_in_mcp_server_output():
    """The tip is only called from ck init; the MCP server never imports or prints it."""
    import compkeeper.mcp_server as mcp_server

    text = open(mcp_server.__file__, encoding="utf-8").read()
    assert "STAR_TIP" not in text and "_maybe_star_tip" not in text and "star_tip" not in text
