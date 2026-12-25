import subprocess
import sys

import pytest

from user_scanner.core import helpers as hl
from user_scanner.utils import update as upd


def test_default_config():
    configs = hl.load_config()
    assert "auto_update_status" in configs
    # Make sure config.json has "auto_update_status" set to true
    assert configs["auto_update_status"]


def test_config_json(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    monkeypatch.setenv("USER_SCANNER_CONFIG", str(cfg))
    configs = hl.load_config()
    assert "auto_update_status" in configs
    # Should be default True
    assert configs["auto_update_status"] is True


def test_config_set(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    monkeypatch.setenv("USER_SCANNER_CONFIG", str(cfg))

    def get_status():
        return hl.load_config()["auto_update_status"]

    hl.save_config_value("auto_update_status", False)
    assert get_status() is False

    hl.save_config_value("auto_update_status", True)
    assert get_status() is True

def test_update_self_prints_message_on_install_failure(monkeypatch, capsys):
    calls = []

    def fake_check_call(cmd, *a, **kw):
        calls.append(cmd)
        if "uninstall" in cmd:
            return 0
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(subprocess, "check_call", fake_check_call)

    result = upd.update_self()

    out = capsys.readouterr().out
    assert "Failed to update user-scanner" in out
    assert len(calls) == 1
    assert calls[0] == [sys.executable, "-m", "pip", "install", "--upgrade", "user-scanner"]
    assert result is False


def test_update_self_returns_true_on_success(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(subprocess, "check_call", lambda cmd: calls.append(cmd))
    monkeypatch.setattr(upd, "get_version", lambda package: "9.9.9")

    assert upd.update_self() is True

    assert calls == [[sys.executable, "-m", "pip", "install", "--upgrade", "user-scanner"]]
    out = capsys.readouterr().out
    assert "Installed Version:" in out
    assert "user-scanner: 9.9.9" in out


@pytest.mark.parametrize("success, exit_code", [(False, 1), (True, 0)])
def test_cli_update_reports_outcome(monkeypatch, capsys, success, exit_code):
    from user_scanner import __main__ as cli

    monkeypatch.setattr(sys, "argv", ["user-scanner", "--update"])
    monkeypatch.setattr(cli, "update_self", lambda: success)

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code == exit_code
    assert ("Update successful" in capsys.readouterr().out) is success
