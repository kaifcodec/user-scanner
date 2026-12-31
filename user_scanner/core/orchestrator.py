import asyncio
from collections import OrderedDict
import contextlib
import contextvars
import inspect
import concurrent.futures
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Union
import threading

import httpx
from colorama import Fore, Style

from user_scanner.core.helpers import (
    ScanConfig,
    find_category,
    get_proxy,
    get_scan_func,
    get_site_name,
    is_loud,
    load_categories,
    load_modules,
    get_global_timeout,
)
from user_scanner.core import limits
from user_scanner.core.result import Result
from user_scanner.core.terminal import scanning_description
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn


MAX_CONCURRENT_REQUESTS = 60
_shared_executor = concurrent.futures.ThreadPoolExecutor(max_workers=max(MAX_CONCURRENT_REQUESTS * 2, 250))

def set_concurrency(val: int):
    # Checked before the executor below is built from it
    val = limits.check_concurrency(val)
    global MAX_CONCURRENT_REQUESTS, _shared_executor
    MAX_CONCURRENT_REQUESTS = val
    desired_workers = max(val * 2, 250)
    if _shared_executor._max_workers != desired_workers:
        old_executor = _shared_executor
        _shared_executor = concurrent.futures.ThreadPoolExecutor(max_workers=desired_workers)
        old_executor.shutdown(wait=False)


class ConcurrencySlot:
    """One place in the scan's concurrency limit, given back exactly once.

    A thread can't be stopped, so a synchronous validator that times out or is
    cancelled keeps running. ``run_sync`` then keeps the slot taken until the
    thread ends, but for at most one more ``timeout``, so that a validator that
    never returns can't stall the scan.
    """

    def __init__(self, sem: asyncio.Semaphore) -> None:
        self._sem = sem
        self._released = False
        self._held_by_thread = False

    async def __aenter__(self) -> "ConcurrencySlot":
        await self._sem.acquire()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if not self._held_by_thread:
            self._release()

    def _release(self) -> None:
        if not self._released:
            self._released = True
            self._sem.release()

    async def run_sync(
        self, timeout: float, func: Callable[..., Result], *args: Any, **kwargs: Any
    ) -> Result:
        """Run a synchronous validator in a thread and wait at most ``timeout`` for it."""
        ctx = contextvars.copy_context()
        thread = _shared_executor.submit(ctx.run, func, *args, **kwargs)
        try:
            return await asyncio.wait_for(asyncio.wrap_future(thread), timeout=timeout)
        finally:
            # Not done means running: a validator still in the queue is cancelled by now
            if not thread.done():
                self._hold_for(thread, timeout)

    def _hold_for(self, thread: "concurrent.futures.Future[Result]", max_seconds: float) -> None:
        self._held_by_thread = True
        loop = asyncio.get_running_loop()
        loop.call_later(max_seconds, self._release)

        def on_thread_end(_: object) -> None:
            # The scan may be over by now, and its event loop closed
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._release)

        thread.add_done_callback(on_thread_end)


async def _async_worker(
    module: ModuleType,
    username: str,
    sem: asyncio.Semaphore,
    configs: ScanConfig,
    printed_cats: Optional[Set] = None,
    cat_override: Optional[str] = None,
    on_start: Optional[Callable[[str], None]] = None
) -> Result:
    async with ConcurrencySlot(sem) as slot:
        site_name = get_site_name(module)
        if on_start:
            on_start(site_name)
        func = get_scan_func(module)
        actual_cat = cat_override or find_category(module) or "Unknown"

        params = {
            "site_name": site_name.capitalize(),
            "username": username,
            "category": actual_cat,
        }

        if not func:
            return Result.error(f"{site_name} has no validate_ function", **params)

        if not configs.allow_loud and is_loud(site_name):
            return Result.skipped().update(**params)

        try:
            module_timeout = (get_global_timeout() or 15.0) + 10.0
            if inspect.iscoroutinefunction(func):
                result = await asyncio.wait_for(func(username), timeout=module_timeout)
            else:
                result = await slot.run_sync(module_timeout, func, username)
        except asyncio.TimeoutError:
            result = Result.error(f"Module execution timed out after {module_timeout}s")
        except Exception as e:
            result = Result.error(e)

        return result.update(**params)


async def _run_batch(
    modules: List[ModuleType],
    username: str,
    configs: ScanConfig,
    printed_cats: Optional[Set] = None,
    cat_override: Optional[str] = None,
    sem: Optional[asyncio.Semaphore] = None,
) -> List[Result]:
    if not modules:
        return []

    if sem is None:
        sem = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    if printed_cats is None:
        printed_cats = set()

    results = []

    category_map: Dict[str, List[ModuleType]] = {}
    for module in modules:
        cat = cat_override or find_category(module) or "Unknown"
        display_cat = cat.capitalize()
        category_map.setdefault(display_cat, []).append(module)

    with _ensure_client_pool():
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            transient=True,
        ) as progress:
            task_id = progress.add_task(scanning_description(username), total=len(modules))

            def on_start_cb(site: str):
                progress.update(task_id, description=scanning_description(username, site))

            # 1. Pre-spawn all tasks for all categories (global concurrency)
            spawned_category_tasks = []
            all_tasks: list[asyncio.Task[Result]] = []
            try:
                for cat_name, cat_modules in category_map.items():
                    tasks = []
                    for module in cat_modules:
                        t = asyncio.create_task(
                            _async_worker(
                                module,
                                username,
                                sem,
                                configs,
                                cat_override=cat_name,
                                on_start=on_start_cb,
                            )
                        )
                        t.add_done_callback(lambda t: progress.advance(task_id))
                        tasks.append(t)
                        all_tasks.append(t)
                    spawned_category_tasks.append((cat_name, tasks))

                # 2. Await tasks category by category to stream grouped output
                for cat_name, tasks in spawned_category_tasks:
                    if not tasks:
                        continue

                    if configs.show_all:
                        if cat_name not in printed_cats:
                            print(f"\n{Fore.MAGENTA}== {cat_name.upper()} SITES =={Style.RESET_ALL}")
                            printed_cats.add(cat_name)

                    for coro in asyncio.as_completed(tasks):
                        result = await coro

                        if configs.show_all or result.is_visible(configs):
                            cat = result.category or cat_name
                            if cat not in printed_cats:
                                print(f"\n{Fore.MAGENTA}== {cat.upper()} SITES =={Style.RESET_ALL}")
                                printed_cats.add(cat)

                        result.show(configs)
                        results.append(result)
            finally:
                for t in all_tasks:
                    if not t.done():
                        t.cancel()

    return results


def run_user_module(
    module: Union[ModuleType, List[ModuleType]], username: str, configs: ScanConfig
) -> List[Result]:
    modules = [module] if isinstance(module, ModuleType) else list(module)
    with _ensure_client_pool():
        return asyncio.run(_run_batch(modules, username, configs, printed_cats=set()))


def run_user_category(
    category_path: Path, username: str, configs: ScanConfig
) -> List[Result]:
    category_name = category_path.stem.capitalize()
    modules = load_modules(category_path)
    printed_cats = set()

    if configs.show_all:
        print(f"\n{Fore.MAGENTA}== {category_name.upper()} SITES =={Style.RESET_ALL}")
        printed_cats.add(category_name)

    with _ensure_client_pool():
        return asyncio.run(
            _run_batch(
                modules,
                username,
                configs,
                printed_cats=printed_cats,
                cat_override=category_name,
            )
        )


async def _run_user_full_async(username: str, configs: ScanConfig) -> List[Result]:
    categories = list(load_categories(no_nsfw=configs.no_nsfw).items())
    all_results = []
    printed_cats = set()

    sem = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    # 1. Pre-spawn all tasks for all categories (global concurrency)
    category_modules = []
    total_tasks = 0
    for cat_name, cat_path in categories:
        display_name = cat_name.capitalize()
        modules = load_modules(cat_path)
        category_modules.append((display_name, modules))
        total_tasks += len(modules)

    # 2. Await tasks category by category to stream grouped output
    with _ensure_client_pool():
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            transient=True,
        ) as progress:
            task_id = progress.add_task(scanning_description(username), total=total_tasks)

            def on_start_cb(site: str):
                progress.update(task_id, description=scanning_description(username, site))

            spawned_category_tasks = []
            all_tasks: list[asyncio.Task[Result]] = []
            try:
                for display_name, modules in category_modules:
                    tasks = []
                    for module in modules:
                        t = asyncio.create_task(
                            _async_worker(module, username, sem, configs, cat_override=display_name, on_start=on_start_cb)
                        )
                        t.add_done_callback(lambda t: progress.advance(task_id))
                        tasks.append(t)
                        all_tasks.append(t)
                    spawned_category_tasks.append((display_name, tasks))

                for display_name, tasks in spawned_category_tasks:
                    if not tasks:
                        continue

                    if configs.show_all:
                        if display_name not in printed_cats:
                            print(f"\n{Fore.MAGENTA}== {display_name.upper()} SITES =={Style.RESET_ALL}")
                            printed_cats.add(display_name)

                    for coro in asyncio.as_completed(tasks):
                        result = await coro

                        if configs.show_all or result.is_visible(configs):
                            cat = result.category or display_name
                            if cat not in printed_cats:
                                print(f"\n{Fore.MAGENTA}== {cat.upper()} SITES =={Style.RESET_ALL}")
                                printed_cats.add(cat)

                        result.show(configs)
                        all_results.append(result)
            finally:
                for t in all_tasks:
                    if not t.done():
                        t.cancel()

    return all_results


def run_user_full(username: str, configs: ScanConfig) -> List[Result]:
    with _ensure_client_pool():
        return asyncio.run(_run_user_full_async(username, configs))


DEFAULT_CLIENT_POOL_SIZE = 64


class _ClientEntry:
    __slots__ = ("client", "in_use", "close_when_idle")

    def __init__(self, client: httpx.Client) -> None:
        self.client = client
        self.in_use = 0
        self.close_when_idle = False


class ClientPool:
    """Scan-owned, bounded LRU pool of ``httpx.Client`` instances.

    Reuses connections within a single scan while keeping open sockets, proxy
    credentials, and DNS/TLS state strictly bounded and closing every client
    when the scan exits (including on exception, timeout, or cancellation).
    """

    def __init__(self, max_size: int = DEFAULT_CLIENT_POOL_SIZE) -> None:
        if isinstance(max_size, bool) or not isinstance(max_size, int) or max_size < 1:
            raise ValueError(f"ClientPool max_size must be a positive int, got {max_size!r}")
        self._max_size = max_size
        self._lock = threading.Lock()
        self._entries: OrderedDict[tuple[bool, Optional[str], bool], _ClientEntry] = OrderedDict()
        self._closed = False

    @property
    def max_size(self) -> int:
        return self._max_size

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._entries)

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    @contextlib.contextmanager
    def acquire(
        self, use_http2: bool, proxy_val: Optional[str], verify: bool = True
    ) -> Iterator[httpx.Client]:
        key = (use_http2, proxy_val, verify)
        entry: Optional[_ClientEntry] = None
        evicted: list[httpx.Client] = []

        with self._lock:
            if not self._closed:
                existing = self._entries.get(key)
                if existing is not None:
                    self._entries.move_to_end(key)
                    existing.in_use += 1
                    entry = existing
                else:
                    if len(self._entries) >= self._max_size:
                        for old_key, old_entry in list(self._entries.items()):
                            if old_entry.in_use == 0:
                                del self._entries[old_key]
                                evicted.append(old_entry.client)
                                if len(self._entries) < self._max_size:
                                    break
                    if len(self._entries) < self._max_size:
                        new_client = httpx.Client(
                            http2=use_http2, proxy=proxy_val, verify=verify
                        )
                        entry = _ClientEntry(new_client)
                        entry.in_use = 1
                        self._entries[key] = entry

        for old_client in evicted:
            old_client.close()

        if entry is None:
            # Pool is closed (e.g. straggler worker after timeout) or completely
            # saturated with active leases: use a one-shot client so the caller
            # neither leaks nor blocks.
            ephemeral = httpx.Client(http2=use_http2, proxy=proxy_val, verify=verify)
            try:
                yield ephemeral
            finally:
                ephemeral.close()
            return

        try:
            yield entry.client
        finally:
            should_close = False
            with self._lock:
                entry.in_use -= 1
                if entry.in_use == 0 and entry.close_when_idle:
                    should_close = True
            if should_close:
                entry.client.close()

    def close(self) -> None:
        """Close all idle clients now and mark active leases to close on release."""
        to_close: list[httpx.Client] = []
        with self._lock:
            self._closed = True
            for entry in self._entries.values():
                if entry.in_use == 0:
                    to_close.append(entry.client)
                else:
                    entry.close_when_idle = True
            self._entries.clear()
        for client in to_close:
            client.close()

    def __enter__(self) -> "ClientPool":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()


_current_client_pool: contextvars.ContextVar[Optional[ClientPool]] = contextvars.ContextVar(
    "user_scanner_client_pool", default=None
)


@contextlib.contextmanager
def scan_client_pool(max_size: int = DEFAULT_CLIENT_POOL_SIZE) -> Iterator[ClientPool]:
    """Bind a scan-owned ``ClientPool`` for the duration of a scan and close it on exit."""
    pool = ClientPool(max_size=max_size)
    token = _current_client_pool.set(pool)
    try:
        yield pool
    finally:
        _current_client_pool.reset(token)
        pool.close()


@contextlib.contextmanager
def _ensure_client_pool(max_size: int = DEFAULT_CLIENT_POOL_SIZE) -> Iterator[ClientPool]:
    """Reuse an enclosing scan's client pool, or create and own one for this call."""
    existing = _current_client_pool.get()
    if existing is not None and not existing.is_closed:
        yield existing
        return
    with scan_client_pool(max_size=max_size) as pool:
        yield pool


@contextlib.contextmanager
def _acquire_client(
    use_http2: bool, proxy_val: Optional[str], verify: bool = True
) -> Iterator[httpx.Client]:
    """Borrow a client from the active scan pool, or use a one-shot client."""
    pool = _current_client_pool.get()
    if pool is not None:
        with pool.acquire(use_http2, proxy_val, verify) as client:
            yield client
        return
    with httpx.Client(http2=use_http2, proxy=proxy_val, verify=verify) as client:
        yield client


def make_request(url: str, **kwargs) -> httpx.Response:
    """Simple wrapper to **httpx.get** that predefines headers and timeout"""
    if "headers" not in kwargs:
        kwargs["headers"] = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "en-US,en;q=0.9",
            "sec-fetch-dest": "document",
        }
    if "show_url" in kwargs:
        kwargs.pop("show_url", None)

    global_timeout = get_global_timeout()
    if global_timeout is not None:
        kwargs["timeout"] = global_timeout
    elif "timeout" not in kwargs:
        kwargs["timeout"] = 5.0

    if "proxy" not in kwargs:
        proxy_val = get_proxy()
    else:
        proxy_val = kwargs.pop("proxy")

    method = kwargs.pop("method", "GET")
    use_http2 = kwargs.pop("http2", False)
    verify = kwargs.pop("verify", True)

    with _acquire_client(use_http2, proxy_val, verify) as client:
        max_retries = 0
        for attempt in range(max_retries + 1):
            try:
                return client.request(method.upper(), url, **kwargs)
            except (httpx.ConnectTimeout, httpx.ReadTimeout) as e:
                if attempt == max_retries:
                    raise e
    raise RuntimeError("Request failed after retries")


def generic_validate(
    url: str, func: Callable[[httpx.Response], Result], **kwargs
) -> Result:
    """
    A generic validate function that makes a request and executes the provided function on the response.
    """
    # Look for 'show_url' in kwargs, if not found, use the request 'url'
    display_url = kwargs.get("show_url", None)

    try:
        response = make_request(url, **kwargs)
        result = func(response)
        # Update the result with the chosen display url
        return result.update(url=display_url)
    except Exception as e:
        return Result.error(e, url=display_url)


def status_validate(
    url: str, available: int | List[int], taken: int | List[int], **kwargs
) -> Result:
    """
    Function that takes a **url** and **kwargs** for the request and
    checks if the request status matches the available or taken.
    **Available** and **Taken** must either be whole numbers or lists of whole numbers.
    """

    def inner(response: httpx.Response):
        # Checks if a number is equal or is contained inside
        def contains(a, b):
            return (isinstance(a, list) and b in a) or (a == b)

        status = response.status_code
        available_value = contains(available, status)
        taken_value = contains(taken, status)

        if available_value and taken_value:
            # Can't be both available and taken
            return Result.error("Invalid status match. Report this on Github.")
        elif available_value:
            return Result.available()
        elif taken_value:
            return Result.taken()
        return Result.error(f"[{status}] Status didn't match. Report this on Github.")

    # We pass all kwargs (including show_url if it exists) to generic_validate
    return generic_validate(url, inner, **kwargs)
