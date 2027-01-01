import asyncio
import gc
import http.server
import threading
import types
import weakref
from types import SimpleNamespace

import pytest
from curl_cffi import Curl

from user_scanner.core import email_orchestrator, engine, impersonate, orchestrator
from user_scanner.core.helpers import ScanConfig
from user_scanner.core.result import Result


class FakeSession:
    """Remembers a cookie like a real session. Tests only hold weak references."""

    made: list = []

    def __init__(self, impersonate=None, proxies=None):
        self.cookie = None
        FakeSession.made.append(weakref.ref(self))

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def request(self, method, url, cookie=None, **kwargs):
        if url.endswith("/fail"):
            try:
                raise OSError("curl error")
            except OSError as e:
                raise RuntimeError("request failed") from e
        sent, self.cookie = self.cookie, self.cookie or cookie
        return SimpleNamespace(status_code=200, sent_cookie=sent)


def alive():
    return sum(ref() is not None for ref in FakeSession.made)


@pytest.fixture(autouse=True)
def no_gc():
    # Sessions must go as soon as they are dropped, not at some later collection
    gc.disable()
    yield
    gc.enable()


@pytest.fixture
def fake_sessions(monkeypatch):
    monkeypatch.setattr(FakeSession, "made", [])
    monkeypatch.setattr(impersonate.cffi, "Session", FakeSession)
    monkeypatch.setattr(impersonate, "get_proxy", lambda: None)


def fake_module(validate, name="site", scan="user_scan"):
    module = types.ModuleType(f"fake.{name}")
    module.__file__ = f"<in-memory>/{scan}/fake/{name}.py"
    setattr(module, f"validate_{name}", validate)
    return module


def scan_username(module, target):
    return orchestrator.run_user_module(module, target, ScanConfig())


def scan_email(module, target):
    return email_orchestrator.run_email_module_batch(module, target, ScanConfig())


def library_check(module, target):
    return [asyncio.run(engine.check(module, target))]


@pytest.mark.parametrize("request_ends", ["ok", "fail"])
@pytest.mark.parametrize("scan", [scan_username, scan_email, library_check])
def test_nothing_is_left_for_the_next_scan(fake_sessions, scan, request_ends):
    sent = []

    def check(target):
        sent.append(impersonate.impersonate_request("https://site.test/", cookie=target).sent_cookie)
        return impersonate.impersonate_validate(
            f"https://site.test/{request_ends}", lambda response: Result.taken()
        )

    async def check_async(target):
        response = await impersonate.impersonate_request_async("https://site.test/", cookie=target)
        sent.append(response.sent_cookie)
        try:
            await impersonate.impersonate_request_async(f"https://site.test/{request_ends}")
            return Result.taken()
        except Exception as e:
            return Result.error(e)

    module = fake_module(check_async if scan is scan_email else check)
    results = scan(module, "alice")
    assert alive() == 0, "the session outlived its scan"
    results += scan(module, "bob")

    assert sent == [None, None]
    assert alive() == 0
    assert [r.to_number() for r in results] == [0 if request_ends == "ok" else 2] * 2


def test_concurrent_scans_do_not_see_each_others_cookies(fake_sessions):
    sent = {}
    both_done = threading.Barrier(2)

    def check(target):
        impersonate.impersonate_request("https://site.test/", cookie=target)
        both_done.wait(5)
        sent[target] = impersonate.impersonate_request("https://site.test/").sent_cookie
        return Result.taken()

    async def scans():
        module = fake_module(check)
        await asyncio.gather(engine.check(module, "alice"), engine.check(module, "bob"))

    asyncio.run(scans())
    assert sent == {"alice": "alice", "bob": "bob"}


def test_each_scan_warms_up_once(fake_sessions, monkeypatch):
    warmups = []
    monkeypatch.setattr(FakeSession, "get", lambda self, url, **kwargs: warmups.append(url))
    modules = [
        fake_module(
            lambda target: impersonate.impersonate_validate(
                "https://site.test/", lambda r: Result.taken(), warmup_url="https://site.test/warm"
            ),
            name,
        )
        for name in ("one", "two", "three")
    ]

    orchestrator.run_user_module(modules, "alice", ScanConfig())
    assert len(warmups) == 1
    orchestrator.run_user_module(modules, "alice", ScanConfig())
    assert len(warmups) == 2


def test_thread_that_outlives_its_scan_finishes_and_leaves_nothing(fake_sessions):
    started, release, done = threading.Event(), threading.Event(), threading.Event()
    sent = []

    def check(target):
        session = impersonate.get_warm_session()
        session.request("GET", "https://site.test/", cookie="mine")
        started.set()
        release.wait(10)
        sent.append(session.request("GET", "https://site.test/").sent_cookie)
        sent.append(impersonate.impersonate_request("https://site.test/").sent_cookie)
        del session
        sent.append(alive())
        done.set()

    async def cancel_while_running():
        with orchestrator._ensure_client_pool():
            scan = asyncio.create_task(
                orchestrator._run_batch([fake_module(check)], "alice", ScanConfig())
            )
            assert await asyncio.to_thread(started.wait, 5)
            scan.cancel()
            with pytest.raises(asyncio.CancelledError):
                await scan

    try:
        asyncio.run(cancel_while_running())
        assert alive() == 1, "the thread still uses its session"
    finally:
        release.set()
    assert done.wait(5)
    # Its own session still works, a new request gets a fresh one, and both are gone
    assert sent == ["mine", None, 0]


def test_sessions_outside_a_scan_are_limited(fake_sessions, monkeypatch):
    for i in range(70):
        monkeypatch.setattr(impersonate, "get_proxy", lambda: f"http://proxy.test:{i}")
        impersonate.impersonate_request("https://site.test/")
        if i == 0:
            first = FakeSession.made[0]
    assert alive() == 64
    assert first() is None, "the least recently used session goes first"


def test_real_curl_handles_are_freed_when_the_scan_ends():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    def open_handles():
        return sum(type(o) is Curl and o._curl is not None for o in gc.get_objects())

    during = []
    all_connected = threading.Barrier(4)

    def check(target):
        impersonate.impersonate_request(url)
        all_connected.wait(10)
        during.append(open_handles())
        all_connected.wait(10)
        # Port 1 refuses the connection, so the result holds a curl_cffi error
        return impersonate.impersonate_validate("http://127.0.0.1:1/", lambda r: Result.taken())

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"
        before = open_handles()
        modules = [fake_module(check, name) for name in ("one", "two", "three", "four")]
        results = orchestrator.run_user_module(modules, "alice", ScanConfig())
        after = open_handles()
        server.shutdown()

    assert min(during) >= before + 4, "every thread has a handle of its own"
    assert [type(r.reason).__name__ for r in results] == ["ConnectionError"] * 4
    assert after == before


# Guards: these also hold when sessions are shared between scans.


def test_steps_of_a_module_share_their_session(fake_sessions):
    sent = []

    def check(target):
        for _ in range(2):
            sent.append(impersonate.impersonate_request("https://site.test/", cookie="step").sent_cookie)
        return Result.taken()

    library_check(fake_module(check), "alice")
    assert sent == [None, "step"]


def test_categories_of_a_library_scan_share_their_sessions(fake_sessions, monkeypatch):
    def check(target):
        impersonate.impersonate_request("https://site.test/")
        return Result.taken()

    monkeypatch.setattr(engine, "load_categories", lambda **kwargs: {"a": "a", "b": "b"})
    monkeypatch.setattr(engine, "load_modules", lambda path: [fake_module(check)])
    results = asyncio.run(engine.check_all("alice", is_email=False))
    assert len(results) == 2
    assert len(FakeSession.made) == 1
