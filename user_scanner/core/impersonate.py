import asyncio
import contextlib
import contextvars
import threading
from collections import OrderedDict
from typing import Callable, Iterator, Literal, Optional

from curl_cffi import requests as cffi

from user_scanner.core.helpers import get_global_timeout, get_proxy
from user_scanner.core.result import Result

DEFAULT_IMPERSONATE = "chrome"
DEFAULT_TIMEOUT = 15.0

MAX_SESSIONS = 64


class _WarmSession:
    def __init__(self, impersonate: str, proxy: Optional[str]) -> None:
        self.session: cffi.Session = cffi.Session(
            # curl_cffi types this as a browser-name Literal; the value is a
            # validated runtime string, so widen it here only.
            impersonate=impersonate,  # type: ignore[arg-type]
            proxies={"http": proxy, "https": proxy} if proxy else None,
        )
        self.warmed: set[str] = set()
        self.lock = threading.Lock()


class SessionPool:
    """The impersonating sessions of one scan, at most ``MAX_SESSIONS`` of them.

    Sessions are dropped, never closed: every thread has its own curl handle, and
    ``Session.close()`` only closes the one of the calling thread (curl_cffi 0.17.1).
    Losing the last reference frees them all, and a thread that is still using the
    session keeps it alive until it is done.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: OrderedDict[tuple[str, Optional[str]], _WarmSession] = OrderedDict()
        self._ended = False

    def get(self, impersonate: str, proxy: Optional[str]) -> _WarmSession:
        key = (impersonate, proxy)
        with self._lock:
            warm = self._sessions.pop(key, None) or _WarmSession(impersonate, proxy)
            # A thread that outlives its scan gets a session of its own
            if not self._ended:
                self._sessions[key] = warm
                if len(self._sessions) > MAX_SESSIONS:
                    self._sessions.popitem(last=False)
            return warm

    def end(self) -> None:
        with self._lock:
            self._ended = True
            self._sessions.clear()


# The default pool serves validators that are called outside any scan
_session_pool: contextvars.ContextVar[SessionPool] = contextvars.ContextVar(
    "user_scanner_session_pool", default=SessionPool()
)


@contextlib.contextmanager
def scan_session_pool() -> Iterator[None]:
    """Give a scan its own sessions, cookies and warm-ups, and drop them on exit."""
    pool = SessionPool()
    token = _session_pool.set(pool)
    try:
        yield
    finally:
        _session_pool.reset(token)
        pool.end()


def impersonate_validate(
    url: str,
    func: Callable[[cffi.Response], Result],
    warmup_url: Optional[str] = None,
    impersonate: str = DEFAULT_IMPERSONATE,
    show_url: Optional[str] = None,
    **kwargs,
) -> Result:
    """Like ``generic_validate`` but routes the request through a browser-
    impersonating curl_cffi session, so it clears TLS-fingerprint bot walls
    (e.g. DataDome) that reject Python's default TLS stack regardless of headers.

    ``warmup_url`` is fetched once per scan and session to obtain the clearance cookie the
    protected endpoint requires; a blocked warm-up still sets that cookie.
    """
    display_url = show_url or url
    try:
        response = impersonate_request(
            url, warmup_url=warmup_url, impersonate=impersonate, **kwargs
        )
        return func(response).update(url=display_url)
    except Exception as e:
        return Result.error(e, url=display_url)


def impersonate_request(
    url: str,
    method: Literal["GET", "POST"] = "GET",
    warmup_url: Optional[str] = None,
    impersonate: str = DEFAULT_IMPERSONATE,
    **kwargs,
) -> cffi.Response:
    """Issue a single request through a warmed, cookie-persistent browser-
    impersonating session and return the raw response. Within a scan it reuses the same
    session as ``impersonate_validate`` for a given (impersonate, proxy), so a
    follow-up call (e.g. a profile API request) inherits the clearance cookie.
    """
    session = _get_warm_session(impersonate, get_proxy(), warmup_url)
    kwargs.setdefault("timeout", _timeout())
    kwargs.setdefault("allow_redirects", False)
    return session.request(method, url, **kwargs)


def get_warm_session(
    impersonate: str = DEFAULT_IMPERSONATE,
    warmup_url: Optional[str] = None,
) -> cffi.Session:
    """Return the scan's browser-impersonating session for the current proxy."""
    return _get_warm_session(impersonate, get_proxy(), warmup_url)


def get_impersonate_timeout() -> float:
    """Return the effective timeout for impersonated requests."""
    return _timeout()


async def impersonate_request_async(
    url: str,
    method: Literal["GET", "POST"] = "GET",
    warmup_url: Optional[str] = None,
    impersonate: str = DEFAULT_IMPERSONATE,
    **kwargs,
) -> cffi.Response:
    """``impersonate_request`` for the async email modules. curl_cffi's session
    API is blocking, so it runs in a worker thread, with the sessions of the current scan.
    """
    return await asyncio.to_thread(
        impersonate_request,
        url,
        method,
        warmup_url=warmup_url,
        impersonate=impersonate,
        **kwargs,
    )


def _get_warm_session(
    impersonate: str, proxy: Optional[str], warmup_url: Optional[str]
) -> cffi.Session:
    warm = _session_pool.get().get(impersonate, proxy)
    if warmup_url and warmup_url not in warm.warmed:
        with warm.lock:
            if warmup_url not in warm.warmed:
                # A blocked (403) warm-up still returns normally and sets the cookie;
                # only a network error leaves the session unwarmed for a later retry.
                warm.session.get(warmup_url, timeout=_timeout())
                warm.warmed.add(warmup_url)

    return warm.session


def _timeout() -> float:
    # Honour the CLI -t flag (get_global_timeout), matching make_request();
    # fall back to DEFAULT_TIMEOUT when the user has not set one.
    global_timeout = get_global_timeout()
    return global_timeout if global_timeout is not None else DEFAULT_TIMEOUT
