"""The real Kaggle adapter's first-run paths: login, old kaggle versions, clear errors. No network."""

import sys

import pytest

from compkeeper.adapter import KaggleAdapter, _check_kaggle_version, _translate
from compkeeper.errors import ApiError, AuthError, UsageError

FAKE_INIT = """
print("Authentication required to call the Kaggle API.\\n\\nkaggle's long help text")
"""
FAKE_API = """
class KaggleApi:
    def authenticate(self):
        print({said!r})
        exit(1)  # the real package uses the builtin exit(), which also closes sys.stdin
"""


def _kaggle_modules():
    return {k: v for k, v in sys.modules.items() if k == "kaggle" or k.startswith("kaggle.")}


@pytest.fixture
def fake_kaggle(tmp_path, monkeypatch):
    """A stand-in `kaggle` package that prints to stdout on import and when login fails, like the real one."""
    saved = _kaggle_modules()

    def make(said):
        pkg = tmp_path / "kaggle"
        (pkg / "api").mkdir(parents=True)
        (pkg / "__init__.py").write_text(FAKE_INIT, encoding="utf-8")
        (pkg / "api" / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "api" / "kaggle_api_extended.py").write_text(FAKE_API.format(said=said), encoding="utf-8")
        for name in _kaggle_modules():
            del sys.modules[name]
        monkeypatch.syspath_prepend(str(tmp_path))

    yield make
    for name in _kaggle_modules():  # put the real kaggle package back for the other tests
        del sys.modules[name]
    sys.modules.update(saved)


def test_no_login_gives_one_clear_message_and_nothing_on_stdout(fake_kaggle, capsys):
    fake_kaggle("Authentication required to call the Kaggle API.\nhelp text")
    with pytest.raises(AuthError) as e:
        KaggleAdapter()._client()
    out = capsys.readouterr()
    assert out.out == ""  # stdout carries --json and the MCP stream
    assert "help text" not in out.err  # kaggle's help is replaced by ck's one Fix line
    assert "kaggle auth login" in e.value.fix and "KAGGLE_API_TOKEN" in e.value.fix
    assert "kaggle.json" in e.value.fix and e.value.exit_code == 3


def test_specific_kaggle_login_errors_are_kept(fake_kaggle, capsys):
    fake_kaggle("Error: Found an API token (KGAT_...) in KAGGLE_KEY.\nAuthentication required to call the Kaggle API.")
    with pytest.raises(AuthError) as e:
        KaggleAdapter()._client()
    assert "Found an API token" in e.value.message and "Authentication required" not in e.value.message
    assert capsys.readouterr().out == ""


def test_old_kaggle_package_gets_an_upgrade_command():
    with pytest.raises(UsageError) as e:
        _check_kaggle_version(lambda name: "1.7.4.5")
    assert "1.7.4.5" in e.value.message and 'pip install -U "kaggle>=' in e.value.fix
    _check_kaggle_version(lambda name: "2.2.6")
    _check_kaggle_version(lambda name: "2.10.0")


def test_401_and_403_say_different_things():
    class Http(Exception):
        def __init__(self, status):
            self.response = type("R", (), {"status_code": status})()

    login, rules = _translate(Http(401), 401), _translate(Http(403), 403)
    assert isinstance(login, AuthError) and "kaggle auth login" in login.fix
    assert isinstance(rules, AuthError) and "accept the rules" in rules.fix and rules.definite


def test_kaggle_api_mismatch_is_not_retried_and_says_how_to_fix():
    calls = []

    def broken(*args, **kwargs):
        calls.append(1)
        raise TypeError("competition_leaderboard_view() got an unexpected keyword argument 'public'")

    with pytest.raises(ApiError) as e:
        KaggleAdapter(min_interval=0)._call(broken)
    assert len(calls) == 1 and "pip install -U compkeeper" in e.value.fix
    assert not e.value.definite  # for a submit, ck still checks Kaggle before any retry


def test_kaggle_exit_without_login_does_not_close_stdin(fake_kaggle, monkeypatch):
    """`ck mcp` reads the protocol from stdin; kaggle's exit() used to close it and hang the server."""
    import io

    stdin = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    fake_kaggle("Authentication required to call the Kaggle API.")
    with pytest.raises(AuthError):
        KaggleAdapter()._client()
    assert sys.stdin is stdin and not stdin.closed


def test_both_adapters_implement_the_adapter_interface():
    from compkeeper.adapter import Adapter, FakeAdapter

    wanted = {n for n in vars(Adapter) if not n.startswith("_")}
    assert wanted, "the Adapter protocol lists no methods"
    for cls in (KaggleAdapter, FakeAdapter):
        missing = {n for n in wanted if not callable(getattr(cls, n, None))}
        assert not missing, f"{cls.__name__} is missing {missing}"
