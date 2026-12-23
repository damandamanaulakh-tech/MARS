"""Row S47 (23 Dec 2026): the optional Kite research script never shows a
token. The login token comes from a hidden prompt or the environment, never
the command line; the access token goes straight to a private file."""
import importlib.util
import os
import stat
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "research" / "tools" / "fetch_kit" / "fetch_kite_ohlcv.py"
LOGIN = "login-TOKEN-9f3a"
ACCESS = "access-TOKEN-77c1"


@pytest.fixture
def kit(tmp_path, monkeypatch):
    """The script loaded as a module, run from an empty folder with no Kite
    variable set. The kiteconnect package is not needed (and is not installed
    where the tests run): the client is only built on first real use."""
    for name in ("KITE_REQUEST_TOKEN", "KITE_ACCESS_TOKEN", "KITE_TOKEN_FILE", "KITE_API_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    spec = importlib.util.spec_from_file_location("fetch_kite_ohlcv_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeKite:
    def __init__(self):
        self.sessions, self.access = [], None

    def generate_session(self, request_token, api_secret=None):
        self.sessions.append(request_token)
        return {"access_token": ACCESS}

    def set_access_token(self, token):
        self.access = token

    def instruments(self, exchange):
        return []


def test_loading_the_script_needs_no_kite_package_and_builds_no_client(kit):
    assert kit._kite is None


def test_auth_saves_the_access_token_privately_and_prints_no_token(kit, monkeypatch, capsys, tmp_path):
    asked = []
    monkeypatch.setattr(kit.getpass, "getpass", lambda prompt="": asked.append(prompt) or LOGIN)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("the login token must not be read with a visible prompt"))
    fake = FakeKite()
    path = kit.auth(kite=fake)
    assert fake.sessions == [LOGIN] and len(asked) == 1
    saved = tmp_path / ".kite_access_token"
    assert Path(path).resolve() == saved.resolve()
    assert saved.read_text().strip() == ACCESS
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    shown = capsys.readouterr()
    for secret in (ACCESS, LOGIN):
        assert secret not in shown.out and secret not in shown.err
    assert ".kite_access_token" in shown.out


def test_the_login_token_can_come_from_the_environment_without_a_prompt(kit, monkeypatch, capsys):
    monkeypatch.setenv("KITE_REQUEST_TOKEN", "  " + LOGIN + "  ")
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: pytest.fail("no prompt when the variable is set"))
    fake = FakeKite()
    kit.auth(kite=fake)
    assert fake.sessions == [LOGIN]
    assert LOGIN not in capsys.readouterr().out


def test_a_token_on_the_command_line_is_refused_and_not_repeated(kit, monkeypatch, capsys, tmp_path):
    fake = FakeKite()
    monkeypatch.setattr(kit, "_kite", fake)
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: pytest.fail("refuse before asking"))
    code = kit.main(["fetch_kite_ohlcv.py", "--auth", LOGIN])
    assert code == 2 and fake.sessions == []
    assert not (tmp_path / ".kite_access_token").exists()
    shown = capsys.readouterr()
    assert LOGIN not in shown.out and LOGIN not in shown.err
    assert "command line" in shown.err and "KITE_REQUEST_TOKEN" in shown.err


def test_auth_alone_asks_at_the_hidden_prompt(kit, monkeypatch, capsys, tmp_path):
    fake = FakeKite()
    monkeypatch.setattr(kit, "_kite", fake)
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: LOGIN)
    assert kit.main(["fetch_kite_ohlcv.py", "--auth"]) == 0
    assert fake.sessions == [LOGIN]
    assert (tmp_path / ".kite_access_token").read_text().strip() == ACCESS


def test_an_empty_login_token_sends_nothing_to_kite(kit, monkeypatch):
    fake = FakeKite()
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: "   ")
    with pytest.raises(SystemExit):
        kit.auth(kite=fake)
    assert fake.sessions == []


def test_an_older_looser_token_file_is_tightened_and_replaced(kit, tmp_path):
    target = tmp_path / ".kite_access_token"
    target.write_text("old-token-that-was-world-readable\n")
    os.chmod(target, 0o644)
    kit.save_access_token(ACCESS)
    assert target.read_text() == ACCESS + "\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_a_new_token_file_is_born_private_even_where_the_mode_cannot_be_changed_later(kit, monkeypatch, tmp_path):
    """Windows has no os.fchmod: the file must already be private when it is
    created, before any token is written to it."""
    monkeypatch.delattr(os, "fchmod", raising=False)
    old_mask = os.umask(0)          # nothing but the script's own mode decides
    try:
        kit.save_access_token(ACCESS)
    finally:
        os.umask(old_mask)
    target = tmp_path / ".kite_access_token"
    assert target.read_text() == ACCESS + "\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_the_token_file_can_be_moved_and_the_fetch_reads_env_first_then_the_file(kit, monkeypatch, tmp_path, capsys):
    elsewhere = tmp_path / "private" / "kite.token"
    elsewhere.parent.mkdir()
    monkeypatch.setenv("KITE_TOKEN_FILE", str(elsewhere))
    kit.save_access_token(ACCESS)
    assert elsewhere.read_text().strip() == ACCESS and not (tmp_path / ".kite_access_token").exists()
    assert kit.load_access_token() == ACCESS
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "from-env")
    assert kit.load_access_token() == "from-env"
    monkeypatch.delenv("KITE_ACCESS_TOKEN")
    fake = FakeKite()
    kit.run(sample_n=1, kite=fake)           # no instruments: nothing is fetched or written
    assert fake.access == ACCESS
    assert ACCESS not in capsys.readouterr().out


def test_the_fetch_stops_with_a_plain_message_when_no_token_is_stored(kit):
    fake = FakeKite()
    with pytest.raises(SystemExit) as stop:
        kit.run(kite=fake)
    assert "--auth" in str(stop.value) and fake.access is None


def test_the_token_file_is_ignored_by_git():
    ignore = (SCRIPT.parents[3] / ".gitignore").read_text().splitlines()
    assert ".kite_access_token" in ignore and ".env" in ignore
