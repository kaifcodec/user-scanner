import pytest
from unittest.mock import patch

from user_scanner.mcp.handlers import call_tool, execute_scan
from user_scanner.core.helpers import ScanConfig
from user_scanner.core.result import Result


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.mark.anyio
async def test_call_tool_unknown():
    with pytest.raises(ValueError, match="Unknown tool"):
        await call_tool("nonexistent_tool", {})


@pytest.mark.anyio
async def test_execute_scan_missing_target():
    with pytest.raises(ValueError, match="Missing 'username' argument"):
        await execute_scan({"category": "social"}, is_email=False)
        
    with pytest.raises(ValueError, match="Missing 'email' argument"):
        await execute_scan({"category": "social"}, is_email=True)


@pytest.mark.anyio
async def test_execute_scan_category_and_module_together():
    with pytest.raises(ValueError, match="Cannot specify both 'category' and 'module'"):
        await execute_scan(
            {"username": "testuser", "category": "social", "module": "github"},
            is_email=False,
        )


@pytest.mark.anyio
async def test_execute_scan_invalid_concurrency():
    from user_scanner.mcp.handlers import _scan_lock

    for invalid_c in [0, -1, -10]:
        with pytest.raises(ValueError, match="Concurrency must be at least 1"):
            await execute_scan({"username": "testuser", "concurrency": invalid_c}, is_email=False)
        assert not _scan_lock.locked()

    with pytest.raises(ValueError, match="Invalid concurrency value"):
        await execute_scan({"username": "testuser", "concurrency": "not_an_int"}, is_email=False)
    assert not _scan_lock.locked()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"timeout": 0}, "greater than 0"),
        ({"timeout": -1}, "greater than 0"),
        ({"timeout": float("nan")}, "finite"),
        ({"timeout": float("inf")}, "finite"),
        ({"timeout": 99999}, "at most"),
        ({"cross_depth": 0}, "at least 1"),
        ({"cross_sweep": -1}, "at least 0"),
        ({"concurrency": True}, "Invalid concurrency value"),
        ({"concurrency": 501}, "must be at most 500"),
        ({"concurrency": 10**18}, "must be at most 500"),
        ({"concurrency": "501"}, "must be at most 500"),
    ],
)
async def test_execute_scan_rejects_out_of_range_numbers(arguments, message):
    from user_scanner.mcp.handlers import _scan_lock

    with pytest.raises(ValueError, match=message):
        await execute_scan({"username": "testuser", **arguments}, is_email=False)
    assert not _scan_lock.locked()


@pytest.mark.anyio
async def test_execute_scan_unknown_module_is_an_error():
    from user_scanner.mcp.handlers import _scan_lock

    with pytest.raises(ValueError, match="Unknown username module 'githb'") as exc_info:
        await execute_scan({"username": "testuser", "module": "githb"}, is_email=False)
    assert "Did you mean: 'github'" in str(exc_info.value)
    assert "list_available_modules" in str(exc_info.value)
    assert not _scan_lock.locked()

    with pytest.raises(ValueError, match="Unknown email module 'no_such_site_xyz'") as exc_info:
        await execute_scan({"email": "test@example.com", "module": "no_such_site_xyz"}, is_email=True)
    assert "Did you mean" not in str(exc_info.value)
    assert "list_available_modules" in str(exc_info.value)
    assert not _scan_lock.locked()


@pytest.mark.anyio
async def test_execute_scan_unknown_category_is_an_error():
    from user_scanner.mcp.handlers import _scan_lock

    # Category names are exact, like the CLI: a different-case spelling is
    # rejected and the correctly cased name is the first suggestion.
    with pytest.raises(ValueError, match="Unknown username category 'Social'") as exc_info:
        await execute_scan({"username": "testuser", "category": "Social"}, is_email=False)
    assert "Did you mean: 'social'" in str(exc_info.value)
    assert not _scan_lock.locked()

    with pytest.raises(ValueError, match="Unknown email category 'gamming'") as exc_info:
        await execute_scan({"email": "test@example.com", "category": "gamming"}, is_email=True)
    assert "'gaming'" in str(exc_info.value)
    assert not _scan_lock.locked()


@pytest.mark.anyio
async def test_execute_scan_unknown_category_respects_no_nsfw():
    # 'adult' exists, but not once no_nsfw excludes it
    with pytest.raises(ValueError, match="Unknown username category 'adult'"):
        await execute_scan(
            {"username": "testuser", "category": "adult", "no_nsfw": True}, is_email=False
        )


@pytest.mark.anyio
@patch("user_scanner.mcp.handlers._run_scan")
@patch("user_scanner.mcp.handlers.set_proxy_manager")
async def test_execute_scan_unknown_scope_never_starts_a_scan(mock_set_proxy, mock_run_scan):
    with pytest.raises(ValueError, match="Unknown username module"):
        await execute_scan(
            {"username": "testuser", "module": "githb", "proxies": ["http://127.0.0.1:8080"]},
            is_email=False,
        )
    mock_set_proxy.assert_not_called()
    mock_run_scan.assert_not_called()


@pytest.mark.anyio
@patch("user_scanner.mcp.handlers._run_scan")
async def test_execute_scan_known_scopes_still_run(mock_run_scan):
    mock_run_scan.return_value = [Result.available()]

    # Module names resolve case-insensitively, exactly like the CLI's -m flag
    await execute_scan({"username": "testuser", "module": "GitHub"}, is_email=False)
    assert mock_run_scan.call_args[0][4] == "GitHub"

    await execute_scan({"username": "testuser", "category": "social"}, is_email=False)
    assert mock_run_scan.call_args[0][3] == "social"

    await execute_scan({"email": "test@example.com", "module": "github"}, is_email=True)
    assert mock_run_scan.call_args[0][4] == "github"


def test_run_scan_rejects_unknown_scope():
    """The thread-side scan must not quietly return [] for a bad scope either."""
    from user_scanner.mcp.handlers import _run_scan

    config = ScanConfig(allow_loud=False, no_nsfw=False, timeout=None)
    with pytest.raises(ValueError, match="Unknown username module 'githb'"):
        _run_scan("testuser", config, False, None, "githb")
    with pytest.raises(ValueError, match="Unknown email category 'gamming'"):
        _run_scan("test@example.com", config, True, "gamming", None)


def test_tool_schema_concurrency_minimum():
    from user_scanner.mcp.schemas import get_tool_list

    tools = get_tool_list()
    scan_tools = [t for t in tools if t.name in ("scan_username", "scan_email")]
    assert len(scan_tools) == 2
    for t in scan_tools:
        conc_prop = t.inputSchema["properties"]["concurrency"]
        assert conc_prop["type"] == "integer"
        assert conc_prop["minimum"] == 1
        assert conc_prop["maximum"] == 500
        props = t.inputSchema["properties"]
        assert props["timeout"]["exclusiveMinimum"] == 0
        assert props["timeout"]["maximum"] == 3600
        assert props["cross_depth"]["minimum"] == 1
        assert props["cross_depth"]["maximum"] == 5
        assert props["cross_sweep"]["minimum"] == 0
        assert props["cross_sweep"]["maximum"] == 20
        assert props["proxies"]["maxItems"] == 1000
        assert props["proxies"]["items"]["maxLength"] == 2048
        if t.name == "scan_username":
            assert props["username"]["minLength"] == 1
            assert props["username"]["maxLength"] == 255
        else:
            assert props["email"]["minLength"] == 3
            assert props["email"]["maxLength"] == 254


@pytest.mark.anyio
@patch("user_scanner.mcp.handlers._run_scan")
@patch("user_scanner.mcp.handlers.set_global_timeout")
@patch("user_scanner.mcp.handlers.set_proxy_manager")
@patch("user_scanner.mcp.handlers.set_user_concurrency")
@patch("user_scanner.mcp.handlers.set_email_concurrency")
async def test_execute_scan_argument_mapping(
    mock_set_email_conc,
    mock_set_user_conc,
    mock_set_proxy,
    mock_set_timeout,
    mock_run_scan,
):
    mock_run_scan.return_value = [Result.available()]
    
    arguments = {
        "username": "testuser",
        "allow_loud": True,
        "no_nsfw": True,
        "timeout": 15,
        "concurrency": 10,
        "proxies": ["http://127.0.0.1:8080"],
    }
    
    await execute_scan(arguments, is_email=False)
    
    # Assert proxies were set
    mock_set_proxy.assert_any_call(proxies=["http://127.0.0.1:8080"])
    
    # Assert timeout was set
    mock_set_timeout.assert_any_call(15.0)
    
    # Assert concurrency was set
    mock_set_user_conc.assert_any_call(10)
    mock_set_email_conc.assert_any_call(10)
    
    # Assert run_scan received correct ScanConfig
    # signature: _run_scan(target, config, is_email, category, module_name)
    call_args = mock_run_scan.call_args[0]
    config = call_args[1]
    
    assert isinstance(config, ScanConfig)
    assert config.allow_loud is True
    assert config.no_nsfw is True
    assert config.timeout == 15.0


@pytest.mark.anyio
@patch("user_scanner.mcp.handlers._run_scan")
async def test_execute_scan_module_normalization(mock_run_scan):
    mock_run_scan.return_value = [Result.available()]
    
    # Passing a module name with a dot (e.g. from the list_available_modules output).
    # Made.porn is an email module, so scan as email: a name that resolves to
    # nothing is an error now.
    arguments = {
        "email": "test@example.com",
        "module": "Made.porn", 
    }
    
    await execute_scan(arguments, is_email=True)
    
    call_args = mock_run_scan.call_args[0]
    module_name = call_args[4]
    
    # It should normalize to an underscore
    assert module_name == "Made_porn"


@pytest.mark.anyio
@patch("user_scanner.mcp.handlers.run_cross_scan")
@patch("user_scanner.mcp.handlers._run_scan")
async def test_execute_scan_cross_scan_runs_off_event_loop(mock_run_scan, mock_cross_scan):
    """run_cross_scan uses asyncio.run() internally, so it must not run on the event loop thread."""
    import asyncio
    import threading

    loop_thread = threading.get_ident()
    seen = {}

    def fake_cross_scan(results, configs, cross_configs):
        seen["thread"] = threading.get_ident()
        # Mirrors the orchestrators, which call asyncio.run() internally.
        asyncio.run(asyncio.sleep(0))
        return [Result.taken()]

    mock_run_scan.return_value = [Result.available()]
    mock_cross_scan.side_effect = fake_cross_scan

    await execute_scan({"username": "testuser", "cross_scan": True}, is_email=False)

    assert seen["thread"] != loop_thread


@pytest.mark.anyio
async def test_cancelling_mcp_scan_defers_cleanup_until_worker_terminates(monkeypatch):
    import asyncio
    import sys
    import threading
    from user_scanner.core import helpers
    from user_scanner.mcp import handlers

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    observations = {}
    original_stdout = sys.stdout

    def worker(*args):
        observations["initial_proxy"] = helpers.get_proxy()
        started.set()
        try:
            assert release.wait(5)
            observations["late_proxy"] = helpers.get_proxy()
            observations["stdout_restored"] = sys.stdout is original_stdout
            return []
        finally:
            finished.set()

    monkeypatch.setattr(handlers, "_run_scan", worker)

    handlers._scan_lock = asyncio.Lock()
    task = asyncio.create_task(
        handlers.execute_scan(
            {"username": "audit", "proxies": ["http://127.0.0.1:12345"]},
            is_email=False,
        )
    )

    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()

    await asyncio.sleep(0.05)
    assert not finished.is_set(), "Worker should still be alive"
    assert handlers._scan_lock.locked(), "Lock must remain held while worker is alive"
    assert helpers.get_proxy() == "http://127.0.0.1:12345", "Proxy must not be cleared while worker is alive"

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert finished.is_set()
    assert not handlers._scan_lock.locked()
    assert helpers.get_proxy() is None
    assert observations == {
        "initial_proxy": "http://127.0.0.1:12345",
        "late_proxy": "http://127.0.0.1:12345",
        "stdout_restored": False,
    }


@pytest.mark.anyio
async def test_cancelling_mcp_cross_scan_defers_cleanup(monkeypatch):
    import asyncio
    import sys
    import threading
    from user_scanner.core import helpers
    from user_scanner.mcp import handlers

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    observations = {}
    original_stdout = sys.stdout

    def fake_run_scan(*args):
        return [Result.taken()]

    def fake_cross_scan(*args):
        observations["initial_proxy"] = helpers.get_proxy()
        started.set()
        try:
            assert release.wait(5)
            observations["late_proxy"] = helpers.get_proxy()
            observations["stdout_restored"] = sys.stdout is original_stdout
            return []
        finally:
            finished.set()

    monkeypatch.setattr(handlers, "_run_scan", fake_run_scan)
    monkeypatch.setattr(handlers, "run_cross_scan", fake_cross_scan)

    handlers._scan_lock = asyncio.Lock()
    task = asyncio.create_task(
        handlers.execute_scan(
            {
                "username": "audit",
                "cross_scan": True,
                "proxies": ["http://127.0.0.1:12345"],
            },
            is_email=False,
        )
    )

    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()

    await asyncio.sleep(0.05)
    assert not finished.is_set(), "Cross-scan worker should still be alive"
    assert handlers._scan_lock.locked(), "Lock must remain held during cross-scan cancellation"
    assert helpers.get_proxy() == "http://127.0.0.1:12345"

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert finished.is_set()
    assert not handlers._scan_lock.locked()
    assert helpers.get_proxy() is None
    assert observations == {
        "initial_proxy": "http://127.0.0.1:12345",
        "late_proxy": "http://127.0.0.1:12345",
        "stdout_restored": False,
    }


@pytest.mark.anyio
@pytest.mark.parametrize("worker_fails", [False, True])
async def test_client_cancellation_waits_without_spinning(monkeypatch, worker_fails):
    import asyncio
    import threading
    import time
    import mcp.types as types
    from mcp.shared.exceptions import McpError
    from mcp.shared.memory import create_connected_server_and_client_session
    from user_scanner.mcp import handlers
    from user_scanner.mcp.server import app

    started = threading.Event()
    release = threading.Event()

    def worker(*args):
        started.set()
        release.wait(10)
        if worker_fails:
            raise RuntimeError("scan failed")
        return []

    monkeypatch.setattr(handlers, "_run_scan", worker)
    monkeypatch.setattr(handlers, "_scan_lock", asyncio.Lock())

    async with create_connected_server_and_client_session(app) as session:
        request_id = session._request_id
        call = asyncio.create_task(session.call_tool("scan_username", {"username": "audit"}))
        assert await asyncio.to_thread(started.wait, 5)
        await session.send_notification(
            types.ClientNotification(
                types.CancelledNotification(
                    method="notifications/cancelled",
                    params=types.CancelledNotificationParams(requestId=request_id),
                )
            )
        )
        with pytest.raises(McpError):
            await call

        cpu_before = time.process_time()
        await asyncio.sleep(1)
        cpu_used = time.process_time() - cpu_before
        still_locked = handlers._scan_lock.locked()
        release.set()

        # The server must survive the late end of the cancelled scan.
        async with handlers._scan_lock:
            pass
        tools = await asyncio.wait_for(session.list_tools(), 5)

    assert still_locked, "Lock must remain held while worker is alive"
    assert cpu_used < 0.5, f"Waiting for the worker used {cpu_used:.2f}s of CPU"
    assert tools.tools


@pytest.mark.anyio
@pytest.mark.parametrize(
    "is_email, arguments, match",
    [
        # Invalid / oversized / control-char usernames
        (False, {"username": "   "}, "must not be empty"),
        (False, {"username": 12345}, "expected string"),
        (False, {"username": True}, "expected string"),
        (False, {"username": "é" * 300}, "at most 255"),
        (False, {"username": "alice\x00bob"}, "control characters"),
        (False, {"username": "alice\nbob"}, "control characters"),
        (False, {"username": "\x1b[31malice"}, "control characters"),
        (False, {"username": "alice\u202ebob"}, "control characters"),
        # Invalid / oversized / control-char emails
        (True, {"email": "not-an-email"}, "Invalid email format"),
        (True, {"email": "user@localhost"}, "Invalid email format"),
        (True, {"email": "a" * 245 + "@example.com"}, "at most 254"),
        (True, {"email": "user@example.com\n"}, "control characters"),
        (True, {"email": 123}, "expected string"),
        # Bool-as-int on numeric fields
        (False, {"username": "testuser", "timeout": True}, "Invalid timeout"),
        (False, {"username": "testuser", "cross_depth": True}, "Invalid cross depth"),
        (False, {"username": "testuser", "cross_sweep": False}, "Invalid cross sweep"),
        # Non-bool values for boolean flags (e.g. "false" must never enable allow_loud)
        (False, {"username": "testuser", "allow_loud": "false"}, "expected boolean"),
        (False, {"username": "testuser", "no_nsfw": 1}, "expected boolean"),
        (False, {"username": "testuser", "cross_scan": "true"}, "expected boolean"),
        # Invalid cross-scan enums and scope types
        (False, {"username": "testuser", "cross_links": "invalid"}, "Invalid cross_links"),
        (False, {"username": "testuser", "cross_emails": 1}, "Invalid cross_emails"),
        (False, {"username": "testuser", "category": 123}, "expected string"),
        (False, {"username": "testuser", "module": ["github"]}, "expected string"),
        (False, {"username": "testuser", "module": "g\x00ithub"}, "control characters"),
        # Proxy list type, count, and URL validation
        (False, {"username": "testuser", "proxies": "http://127.0.0.1:8080"}, "expected list"),
        (False, {"username": "testuser", "proxies": ["http://127.0.0.1:8080"] * 1001}, "at most 1000"),
        (False, {"username": "testuser", "proxies": ["file:///etc/passwd"]}, "Invalid proxy URL"),
        (False, {"username": "testuser", "proxies": ["http://127.0.0.1:8080\r\nBad: 1"]}, "control characters"),
        (False, {"username": "testuser", "proxies": ["   ", "#comment"]}, "No valid proxies"),
    ],
)
@patch("user_scanner.mcp.handlers._run_scan")
@patch("user_scanner.mcp.handlers.set_proxy_manager")
async def test_execute_scan_rejects_malformed_inputs_before_side_effects(
    mock_set_proxy, mock_run_scan, is_email, arguments, match
):
    from user_scanner.mcp.handlers import _scan_lock

    with pytest.raises(ValueError, match=match):
        await execute_scan(arguments, is_email=is_email)
    mock_set_proxy.assert_not_called()
    mock_run_scan.assert_not_called()
    assert not _scan_lock.locked()


@pytest.mark.anyio
async def test_call_tool_and_list_modules_reject_non_strict_types():
    with pytest.raises(ValueError, match="JSON object"):
        await call_tool("scan_username", ["not", "a", "dict"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="expected boolean"):
        await call_tool("list_available_modules", {"is_email": "true"})
    with pytest.raises(ValueError, match="expected boolean"):
        await call_tool("list_available_modules", {"no_nsfw": 1})


@pytest.mark.anyio
async def test_repeated_mcp_scans_rotating_proxies_close_clients_and_keep_executor(monkeypatch):
    import types
    import httpx
    from types import SimpleNamespace
    from user_scanner.core import orchestrator
    from user_scanner.mcp import handlers

    created_clients: list[object] = []

    class TrackingClient:
        def __init__(self, *, http2=False, proxy=None, verify=True):
            self.proxy = proxy
            self.closed = False
            created_clients.append(self)

        def request(self, method, url, **kwargs):
            assert not self.closed
            return SimpleNamespace(status_code=200)

        def close(self):
            self.closed = True

    mod = types.ModuleType("dev.github")
    mod.__file__ = "<in-memory>/dev/github.py"
    setattr(
        mod,
        "validate_github",
        lambda u: orchestrator.status_validate(
            f"http://example.test/{u}", available=200, taken=404
        ),
    )

    monkeypatch.setattr(httpx, "Client", TrackingClient)
    monkeypatch.setattr(handlers, "find_module", lambda name, **kw: [mod])
    monkeypatch.setattr(orchestrator, "find_category", lambda m: "Dev")
    monkeypatch.setattr(orchestrator, "get_site_name", lambda m: "Github")

    exec_before = orchestrator._shared_executor
    for i in range(4):
        proxy_url = f"http://127.0.0.1:{18080 + i}"
        await execute_scan(
            {"username": "testuser", "module": "github", "proxies": [proxy_url]},
            is_email=False,
        )
        assert all(c.closed for c in created_clients)

    assert len(created_clients) == 4
    assert orchestrator._shared_executor is exec_before


@pytest.mark.anyio
@pytest.mark.parametrize("is_email", [False, True])
async def test_execute_scan_does_not_log_target(monkeypatch, caplog, capsys, is_email):
    import logging
    import types

    import httpx
    from user_scanner.mcp import handlers, server

    target = "jane.doe@example.com" if is_email else "jane_doe"

    def lookup(value):
        transport = httpx.MockTransport(lambda request: httpx.Response(200))
        with httpx.Client(transport=transport) as client:
            client.get("https://example.test/users", params={"q": value})
        return Result.taken()

    async def lookup_async(value):
        return lookup(value)

    mod = types.ModuleType("dev.github")
    mod.__file__ = "<in-memory>/dev/github.py"
    setattr(mod, "validate_github", lookup_async if is_email else lookup)
    monkeypatch.setattr(handlers, "find_module", lambda name, **kw: [mod])

    # Same setup as `user-scanner-mcp -v`
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.INFO, logger=server.logger.name)
    key = "email" if is_email else "username"
    content = await execute_scan({key: target, "module": "github"}, is_email=is_email)

    assert target in content[0].text
    assert f"Executing {key} scan" in caplog.text
    captured = capsys.readouterr()
    for output in (caplog.text, captured.out, captured.err):
        # the local part is enough: "@" is percent-encoded in URLs
        assert target.split("@")[0] not in output
