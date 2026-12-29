import json
import sys

import pytest

from user_scanner.core import leakcheck


class DummyResponse:
    def __init__(self, status_code, json_data=None, json_exc=None):
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {}
        self._json_exc = json_exc

    def json(self):
        if self._json_exc:
            raise self._json_exc
        return self._json_data


class DummyClient:
    def __init__(self, response=None, exc=None):
        self._response = response
        self._exc = exc
        self.last_url = None
        self.last_params = None
        self.last_headers = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, params=None, headers=None):
        self.last_url = url
        self.last_params = params
        self.last_headers = headers
        if self._exc:
            raise self._exc
        return self._response


def make_client_factory(response=None, exc=None):
    instances = []

    def factory(*args, **kwargs):
        client = DummyClient(response=response, exc=exc)
        instances.append(client)
        return client

    factory.instances = instances
    return factory


@pytest.fixture(autouse=True)
def reset_rate_limit(monkeypatch):
    monkeypatch.setattr(leakcheck, "_last_request_at", None)


def test_permission_skips_prompt_when_disabled(monkeypatch):
    monkeypatch.setattr(leakcheck, "load_config", lambda: {"auto_leakcheck_prompt": False})
    assert leakcheck.check_leakcheck_permission("bob") is True


def test_permission_yes(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "load_config", lambda: {"auto_leakcheck_prompt": True})
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    assert leakcheck.check_leakcheck_permission("bob") is True
    out = capsys.readouterr().out
    assert "LeakCheck states that it does not store queries: https://leakcheck.io/privacy" in out
    assert "may log queries" not in out


def test_permission_no(monkeypatch):
    monkeypatch.setattr(leakcheck, "load_config", lambda: {"auto_leakcheck_prompt": True})
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert leakcheck.check_leakcheck_permission("bob") is False


def test_permission_dont_ask_again_saves_preference(monkeypatch):
    monkeypatch.setattr(leakcheck, "load_config", lambda: {"auto_leakcheck_prompt": True})
    monkeypatch.setattr("builtins.input", lambda *_: "d")

    saved = {}
    monkeypatch.setattr(
        leakcheck, "update_leakcheck_preference", lambda v: saved.setdefault("value", v)
    )

    assert leakcheck.check_leakcheck_permission("bob") is True
    assert saved["value"] is False


def test_permission_reprompts_on_invalid_input(monkeypatch):
    monkeypatch.setattr(leakcheck, "load_config", lambda: {"auto_leakcheck_prompt": True})
    responses = iter(["bogus", "y"])
    monkeypatch.setattr("builtins.input", lambda *_: next(responses))
    assert leakcheck.check_leakcheck_permission("bob") is True


def test_update_leakcheck_preference_writes_config(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"auto_update_status": True, "auto_leakcheck_prompt": True}))

    monkeypatch.setattr(leakcheck, "_get_config_path", lambda: cfg_path)
    monkeypatch.setattr(leakcheck, "load_config", lambda: json.loads(cfg_path.read_text()))

    leakcheck.update_leakcheck_preference(False)

    saved = json.loads(cfg_path.read_text())
    assert saved["auto_leakcheck_prompt"] is False
    assert saved["auto_update_status"] is True


def test_run_leakcheck_scan_skips_without_permission(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "check_leakcheck_permission", lambda target: False)
    leakcheck.run_leakcheck_scan("bob")
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "username",
    [
        "0123456789abcdef01234567",  # 24 hex chars (email hash ambiguity)
        "a" * 64,  # 64 hex chars (SHA-256 hash ambiguity)
        "123456",  # 6 digits (phone number ambiguity)
        "9876543210",  # 10 digits (phone number ambiguity)
    ],
)
def test_run_leakcheck_skips_ambiguous_usernames(username, monkeypatch, capsys):
    called = False

    def fail_client(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("API should not be called for ambiguous username")

    monkeypatch.setattr(leakcheck.httpx, "Client", fail_client)
    leakcheck.run_leakcheck_scan(username, is_email=False)

    out = capsys.readouterr().out
    assert not called
    assert "Skipping LeakCheck lookup" in out


def test_run_leakcheck_allows_numeric_and_hex_emails(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "check_leakcheck_permission", lambda target: True)
    factory = make_client_factory(
        response=DummyResponse(200, {"success": False, "error": "Not found"})
    )
    monkeypatch.setattr(leakcheck.httpx, "Client", factory)

    leakcheck.run_leakcheck_scan("123456@example.com", is_email=True)
    assert len(factory.instances) == 1
    assert factory.instances[0].last_params == {"check": "123456@example.com"}


def test_run_leakcheck_reports_breaches_attribution_and_ua(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "check_leakcheck_permission", lambda target: True)
    monkeypatch.setattr(leakcheck, "load_local_version", lambda: ("9.9.9", "local"))
    sources = [{"name": f"Site{i}.com", "date": "2024-01"} for i in range(30)]
    sources[0]["date"] = ""
    data = {
        "success": True,
        "found": 30,
        "fields": ["username", "password"],
        "sources": sources,
    }
    factory = make_client_factory(response=DummyResponse(200, data))
    monkeypatch.setattr(leakcheck.httpx, "Client", factory)

    leakcheck.run_leakcheck_scan("user+tag@example.com", is_email=True)

    client = factory.instances[0]
    assert "?" not in client.last_url
    assert client.last_params == {"check": "user+tag@example.com"}
    assert client.last_headers == {"User-Agent": "user-scanner/9.9.9"}

    out = capsys.readouterr().out
    assert "https://leakcheck.io/?from=gh_userscanner_cli" in out
    assert "FOUND 30 DATA BREACH RECORD(S)" in out
    assert "Exposed Fields: username, password" in out
    assert "Site0.com" in out
    assert "Site24.com (2024-01)" in out
    assert "... and 5 more source(s)" in out


def test_run_leakcheck_not_found(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "check_leakcheck_permission", lambda target: True)
    factory = make_client_factory(
        response=DummyResponse(200, {"success": False, "error": "Not found"})
    )
    monkeypatch.setattr(leakcheck.httpx, "Client", factory)

    leakcheck.run_leakcheck_scan("nonexistent_user", is_email=False)
    out = capsys.readouterr().out
    assert "No data found" in out


def test_run_leakcheck_rejected_value(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "check_leakcheck_permission", lambda target: True)
    factory = make_client_factory(
        response=DummyResponse(
            200, {"success": False, "error": "Enter at least 3 characters to search"}
        )
    )
    monkeypatch.setattr(leakcheck.httpx, "Client", factory)

    leakcheck.run_leakcheck_scan("ab", is_email=False)
    out = capsys.readouterr().out
    assert "did not accept query" in out
    assert "Enter at least 3 characters to search" in out


def test_run_leakcheck_http_errors(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "check_leakcheck_permission", lambda target: True)

    monkeypatch.setattr(
        leakcheck.httpx, "Client", make_client_factory(response=DummyResponse(429))
    )
    leakcheck.run_leakcheck_scan("bob")
    assert "rate limit exceeded" in capsys.readouterr().out.lower()

    monkeypatch.setattr(
        leakcheck.httpx, "Client", make_client_factory(response=DummyResponse(500))
    )
    leakcheck.run_leakcheck_scan("bob")
    assert "LeakCheck API error: HTTP 500" in capsys.readouterr().out


def test_run_leakcheck_handles_exception(monkeypatch, capsys):
    monkeypatch.setattr(leakcheck, "check_leakcheck_permission", lambda target: True)
    monkeypatch.setattr(
        leakcheck.httpx, "Client", make_client_factory(exc=RuntimeError("boom"))
    )

    leakcheck.run_leakcheck_scan("bob")
    assert "Error connecting to LeakCheck" in capsys.readouterr().out


def test_wait_for_rate_limit_enforces_one_rps(monkeypatch):
    sleeps = []
    times = iter([100.0, 100.25, 101.0, 102.5, 102.5])
    monkeypatch.setattr(leakcheck.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(leakcheck.time, "sleep", lambda d: sleeps.append(d))

    leakcheck._wait_for_rate_limit()
    assert sleeps == []

    leakcheck._wait_for_rate_limit()
    assert sleeps == [pytest.approx(0.75)]

    leakcheck._wait_for_rate_limit()
    assert sleeps == [pytest.approx(0.75)]


def test_cli_leakcheck_dispatch_and_conflicts(monkeypatch):
    from user_scanner import __main__ as cli

    monkeypatch.setattr(cli, "check_for_updates", lambda: None)
    monkeypatch.setattr(cli, "print_banner", lambda: None)

    calls = []
    monkeypatch.setattr(
        cli, "run_leakcheck_scan", lambda target, is_email: calls.append((target, is_email))
    )

    monkeypatch.setattr(sys, "argv", ["user-scanner", "-e", "a@example.com", "--leakcheck"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    assert calls == [("a@example.com", True)]

    for bad_args in (
        ["user-scanner", "-u", "bob", "--leakcheck", "-m", "github"],
        ["user-scanner", "-u", "bob", "--leakcheck", "-c", "dev"],
        ["user-scanner", "-u", "bob", "--leakcheck", "--cross-scan"],
    ):
        monkeypatch.setattr(sys, "argv", bad_args)
        with pytest.raises(SystemExit) as bad_exc:
            cli.main()
        assert bad_exc.value.code == 1
