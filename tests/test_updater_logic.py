import subprocess

import pytest

from user_scanner.utils import updater_logic


def test_skips_prompt_when_pypi_unreachable(monkeypatch, capsys):
    monkeypatch.setattr(
        updater_logic, "load_config", lambda: {"auto_update_status": True}
    )
    monkeypatch.setattr(updater_logic, "get_pypi_version", lambda url: None)
    monkeypatch.setattr(
        updater_logic, "load_local_version", lambda: ("1.4.1.9", "local")
    )

    called = []
    monkeypatch.setattr("builtins.input", lambda *_: called.append(True))

    updater_logic.check_for_updates()

    out = capsys.readouterr().out
    assert "New version available" not in out
    assert "Could not reach PyPI" in out
    assert called == []  # input() never invoked


def test_prompts_when_real_update_available(monkeypatch, capsys):
    monkeypatch.setattr(
        updater_logic, "load_config", lambda: {"auto_update_status": True}
    )
    monkeypatch.setattr(updater_logic, "get_pypi_version", lambda url: "9.9.9")
    monkeypatch.setattr(
        updater_logic, "load_local_version", lambda: ("1.4.1.9", "local")
    )
    monkeypatch.setattr("builtins.input", lambda _: "n")

    updater_logic.check_for_updates()

    out = capsys.readouterr().out
    assert "New version available" in out


def test_no_prompt_when_up_to_date(monkeypatch, capsys):
    monkeypatch.setattr(
        updater_logic, "load_config", lambda: {"auto_update_status": True}
    )
    monkeypatch.setattr(updater_logic, "get_pypi_version", lambda url: "1.4.1.9")
    monkeypatch.setattr(
        updater_logic, "load_local_version", lambda: ("1.4.1.9", "local")
    )

    called = []
    monkeypatch.setattr("builtins.input", lambda *_: called.append(True))

    updater_logic.check_for_updates()

    out = capsys.readouterr().out
    assert "New version available" not in out
    assert called == []


@pytest.mark.parametrize("success, exit_code", [(False, 1), (True, 0)])
def test_accepted_update_reports_outcome(monkeypatch, capsys, success, exit_code):
    monkeypatch.setattr(
        updater_logic, "load_config", lambda: {"auto_update_status": True}
    )
    monkeypatch.setattr(updater_logic, "get_pypi_version", lambda url: "9.9.9")
    monkeypatch.setattr(
        updater_logic, "load_local_version", lambda: ("1.4.1.9", "local")
    )
    monkeypatch.setattr("builtins.input", lambda _: "y")

    def fake_check_call(cmd):
        if not success and "install" in cmd:
            raise subprocess.CalledProcessError(1, cmd)
        return 0

    monkeypatch.setattr(subprocess, "check_call", fake_check_call)

    with pytest.raises(SystemExit) as exc:
        updater_logic.check_for_updates()

    assert exc.value.code == exit_code
    out = capsys.readouterr().out
    assert ("Update successful" in out) is success
    assert ("Failed to update user-scanner" in out) is (not success)
