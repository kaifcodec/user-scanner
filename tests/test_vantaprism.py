import json
import sys

import httpx
import pytest

from user_scanner.core import vantaprism

MACHINE = {
    "date_compromised": "2025-03-04",
    "stealer_family": "Lumma",
    "os": "Windows 10 Pro",
    "country": "GB",
    "antiviruses": ["Windows Defender"],
    "credentials": 42,
    "top_logins": ["a***e@example.com", "a***1", "b***2", "c***3"],
}


@pytest.fixture
def api(monkeypatch):
    """Serve canned answers through a real httpx client and record the requests."""
    requests = []
    real_client = httpx.Client

    def serve(status=200, exc=None, headers=None, **kwargs):
        def handler(request):
            requests.append(request)
            if exc:
                raise exc
            return httpx.Response(status, headers=headers, **kwargs)

        monkeypatch.setattr(
            vantaprism.httpx,
            "Client",
            lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
        )
        return requests

    monkeypatch.setattr(vantaprism, "check_vantaprism_permission", lambda target: True)
    return serve


def answer(machines, cursor=None):
    return {"data": {"machines": machines}, "nextCursor": cursor}


@pytest.mark.parametrize(
    "saved, replies, allowed",
    [
        (False, [], True),
        (True, ["y"], True),
        (True, ["n"], False),
        (True, ["bogus", "y"], True),
    ],
)
def test_permission(monkeypatch, saved, replies, allowed):
    monkeypatch.setattr(
        vantaprism, "load_config", lambda: {"auto_vantaprism_prompt": saved}
    )
    answers = iter(replies)
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert vantaprism.check_vantaprism_permission("bob") is allowed


def test_dont_ask_again_keeps_other_preferences(tmp_path, monkeypatch):
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"auto_hudson_prompt": True}))
    monkeypatch.setattr(vantaprism, "_get_config_path", lambda: config)
    monkeypatch.setattr(
        vantaprism, "load_config", lambda: json.loads(config.read_text())
    )
    monkeypatch.setattr("builtins.input", lambda *_: "d")

    assert vantaprism.check_vantaprism_permission("bob") is True
    assert json.loads(config.read_text()) == {
        "auto_hudson_prompt": True,
        "auto_vantaprism_prompt": False,
    }


def test_nothing_is_sent_without_permission(api, monkeypatch, capsys):
    requests = api(json=answer([]))
    monkeypatch.setattr(vantaprism, "check_vantaprism_permission", lambda target: False)
    vantaprism.run_vantaprism_scan("bob")
    assert requests == []
    assert capsys.readouterr().out == ""


def test_reports_infections(api, monkeypatch, capsys):
    monkeypatch.setattr(vantaprism, "load_local_version", lambda: ("9.9.9", "local"))
    requests = api(json=answer([MACHINE, {"stealer_family": "\x1b[2JRedLine"}]))
    vantaprism.run_vantaprism_scan("user+tag@example.com", is_email=True)

    assert requests[0].url.path == "/v1/osint/email"
    assert dict(requests[0].url.params) == {"value": "user+tag@example.com"}
    assert requests[0].headers["user-agent"] == "user-scanner/9.9.9"

    out = capsys.readouterr().out
    assert "Data from VantaPrism (https://vantaprism.io)" in out
    assert "FOUND 2 INFOSTEALER INFECTION(S) ASSOCIATED WITH THIS EMAIL" in out
    assert "Stealer Family: Lumma" in out
    assert "Saved Logins: 42" in out
    assert "Sample Logins Found: a***e@example.com, a***1, b***2\n" in out
    assert out.count("Country:") == 1  # missing fields are left out
    assert "\x1b[2J" not in out
    assert "showing the first" not in out


def test_long_answers_are_cut_and_say_so(api, capsys):
    api(json=answer([MACHINE] * 20, cursor="next"))
    vantaprism.run_vantaprism_scan("bob")
    out = capsys.readouterr().out
    assert "FOUND 20+ INFOSTEALER" in out
    assert out.count("Stealer Family:") == vantaprism.MAX_DISPLAY_MACHINES
    assert "showing the first 10" in out


def test_not_found(api, capsys):
    requests = api(json=answer([]))
    vantaprism.run_vantaprism_scan("bob")
    assert requests[0].url.path == "/v1/osint/username"
    assert "No infostealer infections found" in capsys.readouterr().out


@pytest.mark.parametrize(
    "reply, expected",
    [
        ({"status": 429, "headers": {"Retry-After": "7"}}, "Try again in 7s"),
        ({"status": 429}, "rate limit exceeded"),
        ({"status": 400}, "did not accept this username"),
        ({"status": 503}, "API error: HTTP 503"),
        ({"text": "<html>"}, "Unexpected response format"),
        ({"json": {"data": None}}, "Unexpected response format"),
        ({"exc": httpx.ConnectError("boom")}, "Error connecting to VantaPrism: boom"),
    ],
)
def test_errors_are_never_reported_as_not_found(api, capsys, reply, expected):
    api(**reply)
    vantaprism.run_vantaprism_scan("bob")
    out = capsys.readouterr().out
    assert expected in out
    assert "No infostealer infections found" not in out


def test_cli_dispatch_and_conflicts(monkeypatch, capsys):
    from user_scanner import __main__ as cli

    monkeypatch.setattr(cli, "check_for_updates", lambda: None)
    monkeypatch.setattr(cli, "print_banner", lambda: None)
    calls = []
    for name in ("hudson", "leakcheck", "vantaprism"):
        monkeypatch.setattr(
            cli, f"run_{name}_scan", lambda *args, name=name: calls.append((name, *args))
        )

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["user-scanner", *args])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        return exc.value.code

    assert run("-e", "a@example.com", "--vantaprism") == 0
    assert calls == [("vantaprism", "a@example.com", True)]

    calls.clear()
    assert run("-u", "bob", "--hudson", "--vantaprism") == 0
    assert calls == [("hudson", "bob", False), ("vantaprism", "bob", False)]

    calls.clear()
    capsys.readouterr()
    for extra in (["-m", "github"], ["-c", "dev"], ["--cross-scan"]):
        assert run("-u", "bob", "--vantaprism", *extra) == 1
        assert "--vantaprism" in capsys.readouterr().out
    assert calls == []
