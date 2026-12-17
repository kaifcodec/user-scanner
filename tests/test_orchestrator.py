import types
from types import SimpleNamespace

from user_scanner.core import orchestrator
from user_scanner.core.helpers import ScanConfig
from user_scanner.core.result import Result


def test_status_validate_available(monkeypatch):
    monkeypatch.setattr(
        orchestrator,
        "make_request",
        lambda url, **kwargs: SimpleNamespace(status_code=200),
    )

    res = orchestrator.status_validate("http://example.com", available=200, taken=404)
    assert res.to_number() == 1  # AVAILABLE


def test_run_module_single_prints_json_and_csv(capsys):
    module = types.ModuleType("fake.testsite")
    module.__file__ = "<in-memory>/fake/testsite.py"

    def validate_testsite(username):
        return Result.available(username=username)

    setattr(module, "validate_testsite", validate_testsite)

    orchestrator.run_user_module(module, "bob", ScanConfig(show_all=True))
    out = capsys.readouterr().out
    assert "bob" in out  # Needs to be improved


def test_run_checks_category_threaded(monkeypatch, tmp_path):
    # Create a temporary module file to simulate a real module file
    module = types.ModuleType("fake.testsite")
    module.__file__ = str(tmp_path / "category" / "testsite.py")

    def validate(username):
        return Result.taken(username=username)

    setattr(module, "validate_testsite", validate)

    # Patch load_modules to return our single module
    monkeypatch.setattr(orchestrator, "load_modules", lambda p: [module])
    monkeypatch.setattr(orchestrator, "get_site_name", lambda m: "Testsite")

    results = orchestrator.run_user_category(tmp_path, "someone", ScanConfig())
    assert isinstance(results, list)
    assert len(results) == 1
    assert results[0].to_number() == 0  # TAKEN


def test_set_concurrency():
    import pytest
    from user_scanner.core.orchestrator import set_concurrency
    import user_scanner.core.orchestrator as orchestrator
    
    original_max = orchestrator.MAX_CONCURRENT_REQUESTS
    try:
        set_concurrency(10)
        assert orchestrator.MAX_CONCURRENT_REQUESTS == 10
        assert orchestrator._shared_executor._max_workers == max(10 * 2, 250)

        set_concurrency(1)
        assert orchestrator.MAX_CONCURRENT_REQUESTS == 1

        with pytest.raises(ValueError, match="Concurrency must be at least 1"):
            set_concurrency(0)

        with pytest.raises(ValueError, match="Concurrency must be at least 1"):
            set_concurrency(-5)
    finally:
        set_concurrency(original_max)


def test_run_batch_multiple_categories_grouped(capsys, monkeypatch):
    mod1 = types.ModuleType("cat_a.site1")
    mod1.__file__ = "/path/to/user_scan/cat_a/site1.py"
    setattr(mod1, "validate_site1", lambda u: Result.taken(username=u))

    mod2 = types.ModuleType("cat_b.site2")
    mod2.__file__ = "/path/to/user_scan/cat_b/site2.py"
    setattr(mod2, "validate_site2", lambda u: Result.taken(username=u))

    mod3 = types.ModuleType("cat_a.site3")
    mod3.__file__ = "/path/to/user_scan/cat_a/site3.py"
    setattr(mod3, "validate_site3", lambda u: Result.taken(username=u))

    monkeypatch.setattr(orchestrator, "find_category", lambda m: m.__name__.split(".")[0].capitalize())
    monkeypatch.setattr(orchestrator, "get_site_name", lambda m: m.__name__.split(".")[-1].capitalize())

    results = orchestrator.run_user_module([mod1, mod2, mod3], "alice", ScanConfig(show_all=True))
    assert len(results) == 3

    out = capsys.readouterr().out
    assert "== CAT_A SITES ==" in out
    assert "== CAT_B SITES ==" in out

    cat_a_pos = out.find("== CAT_A SITES ==")
    cat_b_pos = out.find("== CAT_B SITES ==")
    assert cat_a_pos != -1 and cat_b_pos != -1
    assert cat_a_pos < cat_b_pos

    site1_pos = out.find("Site1")
    site2_pos = out.find("Site2")
    site3_pos = out.find("Site3")

    # Site1 and Site3 belong to Cat_a and must appear BEFORE Cat_b header
    assert cat_a_pos < site1_pos < cat_b_pos
    assert cat_a_pos < site3_pos < cat_b_pos
    # Site2 belongs to Cat_b and must appear AFTER Cat_b header
    assert site2_pos > cat_b_pos


def test_set_concurrency_rejects_huge_values_before_building_an_executor():
    from unittest.mock import patch
    import pytest
    import user_scanner.core.orchestrator as orchestrator

    before = (orchestrator.MAX_CONCURRENT_REQUESTS, orchestrator._shared_executor)
    with patch("concurrent.futures.ThreadPoolExecutor") as pool:
        for value in [501, 10**18, True, "501"]:
            with pytest.raises(ValueError):
                orchestrator.set_concurrency(value)
        pool.assert_not_called()
    assert (orchestrator.MAX_CONCURRENT_REQUESTS, orchestrator._shared_executor) == before


def test_set_concurrency_accepts_the_maximum():
    import user_scanner.core.orchestrator as orchestrator

    original = orchestrator.MAX_CONCURRENT_REQUESTS
    try:
        orchestrator.set_concurrency(500)
        assert orchestrator.MAX_CONCURRENT_REQUESTS == 500
        assert orchestrator._shared_executor._max_workers == 1000
    finally:
        orchestrator.set_concurrency(original)


def test_set_concurrency_reuses_executor_when_worker_cap_unchanged():
    import user_scanner.core.orchestrator as orchestrator

    original = orchestrator.MAX_CONCURRENT_REQUESTS
    try:
        orchestrator.set_concurrency(60)
        exec_before = orchestrator._shared_executor
        orchestrator.set_concurrency(60)
        orchestrator.set_concurrency(10)
        assert orchestrator._shared_executor is exec_before
    finally:
        orchestrator.set_concurrency(original)


def test_rotating_proxies_across_scans_closes_all_clients_and_stays_bounded(monkeypatch):
    import httpx
    from user_scanner.core import helpers

    created: list[object] = []

    class TrackingClient:
        def __init__(self, *, http2=False, proxy=None, verify=True):
            self.http2 = http2
            self.proxy = proxy
            self.verify = verify
            self.closed = False
            self.requests = 0
            created.append(self)

        def request(self, method, url, **kwargs):
            assert not self.closed, "Client must not be used after close()"
            self.requests += 1
            return SimpleNamespace(status_code=200)

        def close(self):
            self.closed = True

    monkeypatch.setattr(httpx, "Client", TrackingClient)
    monkeypatch.setattr(orchestrator, "DEFAULT_CLIENT_POOL_SIZE", 4)

    # Rotate through 3 distinct proxy batches across 3 sequential scans
    try:
        for batch in range(3):
            proxies = [f"http://127.0.0.1:{9000 + batch * 20 + i}" for i in range(10)]
            helpers.set_proxy_manager(proxies=proxies)

            modules = []
            for idx in range(10):
                mod = types.ModuleType(f"cat.site{idx}")
                mod.__file__ = f"<in-memory>/cat/site{idx}.py"

                def _val(username, _i=idx):
                    resp = orchestrator.make_request(f"http://example.test/{username}/{_i}")
                    assert resp.status_code == 200
                    return Result.available(username=username)

                setattr(mod, f"validate_site{idx}", _val)
                modules.append(mod)

            results = orchestrator.run_user_module(modules, "alice", ScanConfig())
            assert len(results) == 10
            assert all(c.closed for c in created), "Every client must be closed after scan finishes"
    finally:
        helpers.set_proxy_manager(proxies=None)

    assert len(created) >= 30
    assert all(c.closed for c in created)
    assert not hasattr(orchestrator, "_clients")


def test_client_pool_bounds_size_and_reuses_clients_within_scan(monkeypatch):
    import httpx

    created: list[object] = []

    class TrackingClient:
        def __init__(self, *, http2=False, proxy=None, verify=True):
            self.key = (http2, proxy, verify)
            self.closed = False
            self.requests = 0
            created.append(self)

        def request(self, method, url, **kwargs):
            assert not self.closed
            self.requests += 1
            return SimpleNamespace(status_code=200)

        def close(self):
            self.closed = True

    monkeypatch.setattr(httpx, "Client", TrackingClient)

    with orchestrator.scan_client_pool(max_size=3) as pool:
        # Repeated requests to the same proxy reuse one client
        for _ in range(4):
            orchestrator.make_request("http://example.test/a", proxy="http://127.0.0.1:8001")
        assert pool.size == 1
        assert len(created) == 1
        assert created[0].requests == 4

        # Rotating across more proxies than max_size evicts and closes old idle clients
        for port in range(8002, 8010):
            orchestrator.make_request("http://example.test/b", proxy=f"http://127.0.0.1:{port}")
            assert pool.size <= 3
            open_clients = [c for c in created if not c.closed]
            assert len(open_clients) <= 3

    assert pool.is_closed
    assert pool.size == 0
    assert all(c.closed for c in created)


def test_standalone_make_request_closes_ephemeral_client(monkeypatch):
    import httpx

    created: list[object] = []

    class TrackingClient:
        def __init__(self, *, http2=False, proxy=None, verify=True):
            self.closed = False
            created.append(self)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            self.close()

        def request(self, method, url, **kwargs):
            return SimpleNamespace(status_code=200)

        def close(self):
            self.closed = True

    monkeypatch.setattr(httpx, "Client", TrackingClient)

    resp = orchestrator.make_request("http://example.test/standalone", proxy="http://127.0.0.1:8888")
    assert resp.status_code == 200
    assert len(created) == 1
    assert created[0].closed is True


def test_client_pool_defers_close_for_in_flight_lease_and_closes_on_exception(monkeypatch):
    import httpx
    import pytest

    created: list[object] = []

    class TrackingClient:
        def __init__(self, *, http2=False, proxy=None, verify=True):
            self.closed = False
            created.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr(httpx, "Client", TrackingClient)

    # 1. Closing pool while a lease is in-flight defers closing until release
    pool = orchestrator.ClientPool(max_size=2)
    with pool.acquire(False, "http://127.0.0.1:8001", True) as active_client:
        pool.close()
        assert active_client.closed is False
        # Subsequent acquire on a closed pool uses a closed-on-exit ephemeral client
        with pool.acquire(False, "http://127.0.0.1:8002", True) as straggler:
            assert straggler is not active_client
            assert straggler.closed is False
        assert straggler.closed is True
    assert active_client.closed is True

    # 2. Exceptions inside scan_client_pool still close every client
    before = len(created)
    with pytest.raises(RuntimeError, match="boom"):
        with orchestrator.scan_client_pool(max_size=2) as err_pool:
            with err_pool.acquire(False, "http://127.0.0.1:8003", True):
                pass
            raise RuntimeError("boom")
    assert all(c.closed for c in created[before:])


def test_real_http_clients_close_after_scan_over_local_socket():
    import http.server
    import threading
    import httpx

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, format, *args):
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    real_clients: list[httpx.Client] = []
    orig_client = httpx.Client

    class SpyHttpxClient(orig_client):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            real_clients.append(self)

    mod = types.ModuleType("local.probe")
    mod.__file__ = "<in-memory>/local/probe.py"
    setattr(
        mod,
        "validate_probe",
        lambda u: orchestrator.status_validate(
            f"http://127.0.0.1:{port}/{u}", available=200, taken=404
        ),
    )

    try:
        httpx.Client = SpyHttpxClient  # type: ignore[misc]
        results = orchestrator.run_user_module([mod, mod], "alice", ScanConfig())
        assert len(results) == 2
        assert all(r.to_number() == 1 for r in results)
        # Reused a single real client within the scan and closed it on exit
        assert len(real_clients) == 1
        assert real_clients[0].is_closed is True
    finally:
        httpx.Client = orig_client  # type: ignore[misc]
        server.shutdown()
        server.server_close()


def test_async_cancellation_and_engine_category_close_all_clients(monkeypatch, tmp_path):
    import asyncio
    import threading
    import httpx
    import pytest
    from user_scanner.core import engine

    created: list[object] = []

    class TrackingClient:
        def __init__(self, *, http2=False, proxy=None, verify=True):
            self.closed = False
            created.append(self)

        def request(self, method, url, **kwargs):
            assert not self.closed
            return SimpleNamespace(status_code=200)

        def close(self):
            self.closed = True

    monkeypatch.setattr(httpx, "Client", TrackingClient)

    # 1. Library-mode engine.check_category shares one bounded pool and closes it on return
    mod_a = types.ModuleType("cat.site_a")
    mod_a.__file__ = str(tmp_path / "user_scan" / "dev" / "site_a.py")
    setattr(
        mod_a,
        "validate_site_a",
        lambda u: orchestrator.status_validate(
            f"http://example.test/{u}", available=200, taken=404, proxy="http://127.0.0.1:8123"
        ),
    )
    monkeypatch.setattr(engine, "load_categories", lambda **kw: {"dev": tmp_path})
    monkeypatch.setattr(engine, "load_modules", lambda p: [mod_a, mod_a])

    res = asyncio.run(engine.check_category("dev", "alice", is_email=False))
    assert len(res) == 2
    assert len(created) == 1
    assert created[0].closed is True

    # 2. Cancelling _run_batch mid-flight defers close until active worker finishes, then closes
    started = threading.Event()
    release = threading.Event()

    mod_slow = types.ModuleType("cat.slow")
    mod_slow.__file__ = "<in-memory>/cat/slow.py"

    def slow_validate(u):
        with orchestrator._acquire_client(False, "http://127.0.0.1:8124", True):
            started.set()
            assert release.wait(5)
        return Result.available(username=u)

    setattr(mod_slow, "validate_slow", slow_validate)

    async def cancel_mid_scan():
        task = asyncio.create_task(
            orchestrator._run_batch([mod_slow], "alice", ScanConfig())
        )
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # Active worker still holds lease -> client not closed prematurely
        assert created[-1].closed is False
        release.set()
        await asyncio.to_thread(lambda: None)

    asyncio.run(cancel_mid_scan())
    # Wait briefly for worker thread finally block to run close()
    for _ in range(50):
        if created[-1].closed:
            break
        threading.Event().wait(0.02)
    assert created[-1].closed is True
