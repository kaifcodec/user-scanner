import json

from user_scanner.core import darkradar


class DummyResponse:
    def __init__(self, status_code, json_data=None):
        self.status_code = status_code
        self._json_data = json_data or {}

    def json(self):
        return self._json_data


class DummyClient:
    def __init__(self, response=None, exc=None):
        self._response = response
        self._exc = exc
        self.last_url = None
        self.last_params = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get(self, url, params=None):
        self.last_url = url
        self.last_params = params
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


def test_permission_skips_prompt_when_disabled(monkeypatch):
    monkeypatch.setattr(darkradar, "load_config", lambda: {"auto_darkradar_prompt": False})
    assert darkradar.check_darkradar_permission("bob") is True


def test_permission_no(monkeypatch):
    monkeypatch.setattr(darkradar, "load_config", lambda: {"auto_darkradar_prompt": True})
    monkeypatch.setattr("builtins.input", lambda *_: "n")
    assert darkradar.check_darkradar_permission("bob") is False


def test_permission_dont_ask_again_saves_preference(monkeypatch):
    monkeypatch.setattr(darkradar, "load_config", lambda: {"auto_darkradar_prompt": True})
    monkeypatch.setattr("builtins.input", lambda *_: "d")
    saved = {}
    monkeypatch.setattr(darkradar, "update_darkradar_preference", lambda v: saved.setdefault("value", v))
    assert darkradar.check_darkradar_permission("bob") is True
    assert saved["value"] is False


def test_update_darkradar_preference_writes_config(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"auto_update_status": True, "auto_darkradar_prompt": True}))
    monkeypatch.setattr(darkradar, "_get_config_path", lambda: cfg_path)
    monkeypatch.setattr(darkradar, "load_config", lambda: json.loads(cfg_path.read_text()))
    darkradar.update_darkradar_preference(False)
    saved = json.loads(cfg_path.read_text())
    assert saved["auto_darkradar_prompt"] is False
    assert saved["auto_update_status"] is True


def test_run_darkradar_scan_skips_without_permission(monkeypatch, capsys):
    monkeypatch.setattr(darkradar, "check_darkradar_permission", lambda target: False)
    darkradar.run_darkradar_scan("bob")
    assert capsys.readouterr().out == ""


def test_run_darkradar_scan_reports_found(monkeypatch, capsys):
    monkeypatch.setattr(darkradar, "check_darkradar_permission", lambda target: True)
    body = {
        "success": True,
        "data": {
            "level": "teaser",
            "searchType": "email",
            "found": True,
            "lastSeen": "2026-11",
            "services": "100-999",
            "stealerFamily": "LUMMAC",
            "source": {"name": "Dark Radar", "url": "https://darkradar.com", "details": "https://darkradar.com/register"},
        },
    }
    factory = make_client_factory(response=DummyResponse(200, body))
    monkeypatch.setattr(darkradar.httpx, "Client", factory)
    darkradar.run_darkradar_scan("bob@example.com", is_email=True)
    out = capsys.readouterr().out
    assert "APPEARS IN INFOSTEALER LOGS" in out
    assert "LUMMAC" in out
    assert "2026-11" in out
    assert factory.instances[0].last_params == {"searchType": "email", "searchValue": "bob@example.com"}


def test_run_darkradar_scan_not_found(monkeypatch, capsys):
    monkeypatch.setattr(darkradar, "check_darkradar_permission", lambda target: True)
    body = {"success": True, "data": {"level": "teaser", "searchType": "username", "found": False}}
    monkeypatch.setattr(darkradar.httpx, "Client", make_client_factory(response=DummyResponse(200, body)))
    darkradar.run_darkradar_scan("bob")
    assert "No infostealer records found" in capsys.readouterr().out


def test_run_darkradar_scan_rate_limited(monkeypatch, capsys):
    monkeypatch.setattr(darkradar, "check_darkradar_permission", lambda target: True)
    body = {"success": False, "message": "You have reached today's free search limit."}
    monkeypatch.setattr(darkradar.httpx, "Client", make_client_factory(response=DummyResponse(429, body)))
    darkradar.run_darkradar_scan("bob")
    assert "free search limit" in capsys.readouterr().out


def test_run_darkradar_scan_connection_error(monkeypatch, capsys):
    monkeypatch.setattr(darkradar, "check_darkradar_permission", lambda target: True)
    monkeypatch.setattr(darkradar.httpx, "Client", make_client_factory(exc=RuntimeError("boom")))
    darkradar.run_darkradar_scan("bob")
    assert "Error connecting to Dark Radar" in capsys.readouterr().out
