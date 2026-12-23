"""Row S47 (23 Dec 2026): the optional Kite research script never shows a
token. The login token comes from a hidden prompt (or a parent program's
environment), never the command line; the access token goes straight to a
file and is never printed."""
import importlib.util
import os
import stat
import sys
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "research" / "tools" / "fetch_kit" / "fetch_kite_ohlcv.py"
LOGIN = "login-TOKEN-9f3a"
ACCESS = "access-TOKEN-77c1"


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


@pytest.fixture
def kit(tmp_path, monkeypatch):
    """The script as a module, run from an empty folder. Its .env reader is
    switched off, so a real .env on the machine is neither read nor used."""
    before = dict(os.environ)
    spec = importlib.util.spec_from_file_location("fetch_kite_ohlcv_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert dict(os.environ) == before, "loading the script must not change the environment"
    assert module._kite is None, "loading the script must not build a client"
    for name in ("KITE_REQUEST_TOKEN", "KITE_ACCESS_TOKEN", "KITE_TOKEN_FILE", "KITE_API_SECRET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(module, "load_env", lambda: None)
    monkeypatch.chdir(tmp_path)
    module.fake = FakeKite()
    monkeypatch.setattr(module, "_kite", module.fake)
    return module


@pytest.fixture
def typed(kit, monkeypatch):
    asked = []
    monkeypatch.setattr(kit.getpass, "getpass", lambda prompt="": asked.append(prompt) or LOGIN)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("a visible prompt was used"))
    return asked


def _shown(capsys):
    out = capsys.readouterr()
    return out.out + out.err


def test_loading_the_script_reads_no_env_file(monkeypatch):
    """The first cut called load_dotenv() on import: a test run on a machine
    with a .env then carried its keys into every later test."""
    fake = SimpleNamespace(load_dotenv=lambda *a, **k: pytest.fail(".env read on import"))
    monkeypatch.setitem(sys.modules, "dotenv", fake)
    spec = importlib.util.spec_from_file_location("fetch_kite_import_only", SCRIPT)
    spec.loader.exec_module(importlib.util.module_from_spec(spec))


def test_auth_saves_the_access_token_and_prints_no_token(kit, typed, capsys, tmp_path):
    assert kit.main(["--auth"]) == 0
    assert kit.fake.sessions == [LOGIN] and len(typed) == 1 and kit.fake.access is None
    saved = tmp_path / ".kite_access_token"
    assert saved.read_text() == ACCESS + "\n"
    assert stat.S_IMODE(saved.stat().st_mode) == 0o600
    shown = _shown(capsys)
    assert ACCESS not in shown and LOGIN not in shown and ".kite_access_token" in shown


def test_the_login_token_may_come_from_the_environment_and_says_so(kit, monkeypatch, capsys):
    monkeypatch.setenv("KITE_REQUEST_TOKEN", "  " + LOGIN + "  ")
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: pytest.fail("no prompt when the variable is set"))
    kit.main(["--auth"])
    shown = _shown(capsys)
    assert kit.fake.sessions == [LOGIN] and LOGIN not in shown
    assert "KITE_REQUEST_TOKEN" in shown and "works once" in shown


@pytest.mark.parametrize("argv", [["--auth", LOGIN], ["--auth=" + LOGIN], [LOGIN], [LOGIN, "--auth"],
                                  ["-auth", LOGIN], ["--sample", LOGIN], ["--aut"]])
def test_a_token_on_the_command_line_is_refused_and_never_repeated(kit, monkeypatch, capsys, tmp_path, argv):
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: pytest.fail("refuse before asking"))
    (tmp_path / ".kite_access_token").write_text("stored\n")
    with pytest.raises(SystemExit) as stop:
        kit.main(argv)
    assert stop.value.code == 2
    assert kit.fake.sessions == [] and kit.fake.access is None         # no login, and no fetch either
    shown = _shown(capsys)
    assert LOGIN not in shown and "command line" in shown and "hidden prompt" in shown


def test_help_prints_help_and_fetches_nothing(kit, capsys, tmp_path):
    (tmp_path / ".kite_access_token").write_text("stored\n")
    with pytest.raises(SystemExit) as stop:
        kit.main(["--help"])
    assert stop.value.code == 0 and kit.fake.access is None and "--auth" in _shown(capsys)


@pytest.mark.parametrize("argv", [["--auth", "--sample", "3"], ["--sample", "3", "--auth"]])
def test_auth_and_sample_together_log_in_and_then_fetch(kit, typed, argv):
    assert kit.main(argv) == 0
    assert kit.fake.sessions == [LOGIN] and kit.fake.access == ACCESS


def test_an_empty_login_token_sends_nothing(kit, monkeypatch):
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: "   ")
    with pytest.raises(SystemExit):
        kit.main(["--auth"])
    assert kit.fake.sessions == []


def test_a_window_that_cannot_hide_typing_stops_the_login(kit, monkeypatch, capsys):
    def echoing(prompt=""):
        warnings.warn("Can not control echo on the terminal.", kit.getpass.GetPassWarning)
        return LOGIN
    monkeypatch.setattr(kit.getpass, "getpass", echoing)
    with pytest.raises(SystemExit) as stop:
        kit.main(["--auth"])
    assert "cannot hide" in str(stop.value) and kit.fake.sessions == []


@pytest.mark.parametrize("where", ["a_folder", "missing/place/token"])
def test_a_path_that_cannot_be_written_stops_before_the_one_time_token_is_spent(kit, monkeypatch, tmp_path, where):
    (tmp_path / "a_folder").mkdir()
    monkeypatch.setenv("KITE_TOKEN_FILE", str(tmp_path / where))
    monkeypatch.setattr(kit.getpass, "getpass", lambda *a: pytest.fail("the login token was asked for"))
    with pytest.raises(SystemExit) as stop:
        kit.main(["--auth"])
    assert "cannot be written" in str(stop.value) and kit.fake.sessions == []


def test_a_home_folder_path_is_understood(kit, typed, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("KITE_TOKEN_FILE", "~/kite.token")
    kit.main(["--auth"])
    assert (tmp_path / "kite.token").read_text().strip() == ACCESS
    assert kit.load_access_token() == ACCESS


def test_a_failed_login_keeps_the_token_already_stored(kit, typed, monkeypatch, tmp_path):
    (tmp_path / ".kite_access_token").write_text("yesterday\n")
    monkeypatch.setattr(kit.fake, "generate_session", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("refused")))
    with pytest.raises(RuntimeError):
        kit.main(["--auth"])
    assert (tmp_path / ".kite_access_token").read_text() == "yesterday\n"


def test_an_older_looser_longer_file_is_tightened_and_fully_replaced(kit, typed, tmp_path):
    target = tmp_path / ".kite_access_token"
    target.write_text("an-older-and-much-longer-token-that-anyone-could-read\n")
    os.chmod(target, 0o644)
    kit.main(["--auth"])
    assert target.read_text() == ACCESS + "\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_a_new_file_is_created_private_not_narrowed_later(kit, typed, monkeypatch, tmp_path):
    monkeypatch.delattr(os, "fchmod", raising=False)
    old_mask = os.umask(0)              # nothing but the script's own mode decides
    try:
        kit.main(["--auth"])
    finally:
        os.umask(old_mask)
    assert stat.S_IMODE((tmp_path / ".kite_access_token").stat().st_mode) == 0o600


def test_the_token_just_saved_beats_an_old_one_in_the_environment(kit, typed, monkeypatch):
    """The old script told people to paste the token into .env; that value is
    a day old the next morning and must not win over today's login."""
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "yesterday-from-env")
    assert kit.load_access_token() == "yesterday-from-env"      # nothing saved yet
    kit.main(["--auth"])
    kit.main(["--sample", "1"])
    assert kit.fake.access == ACCESS


def test_a_different_token_in_the_environment_is_not_passed_over_in_silence(kit, monkeypatch, capsys, tmp_path):
    (tmp_path / ".kite_access_token").write_text("from-file\n")
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "from-env")
    assert kit.load_access_token() == "from-file"
    said = _shown(capsys)
    assert "KITE_ACCESS_TOKEN holds a different one" in said and "from-env" not in said and "from-file" not in said
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "from-file")
    kit.load_access_token()
    assert _shown(capsys) == ""


def test_the_fetch_names_what_is_wrong_when_there_is_no_token(kit, monkeypatch, tmp_path):
    with pytest.raises(SystemExit) as stop:
        kit.main([])
    assert "--auth" in str(stop.value) and kit.fake.access is None
    (tmp_path / "a_folder").mkdir()
    monkeypatch.setenv("KITE_TOKEN_FILE", str(tmp_path / "a_folder"))
    with pytest.raises(SystemExit) as stop:
        kit.main([])
    assert "cannot be read" in str(stop.value)


def test_the_token_file_is_ignored_by_git():
    ignore = (SCRIPT.parents[3] / ".gitignore").read_text().splitlines()
    assert ".kite_access_token" in ignore and ".env" in ignore
