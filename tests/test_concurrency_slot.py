import asyncio
import concurrent.futures
import gc
import threading
import types

import pytest

from user_scanner.core import email_orchestrator, orchestrator
from user_scanner.core.helpers import ScanConfig
from user_scanner.core.result import Result

both_orchestrators = pytest.mark.parametrize(
    "orch", [orchestrator, email_orchestrator], ids=["username", "email"]
)


class CountingSemaphore(asyncio.Semaphore):
    releases = 0

    def release(self):
        self.releases += 1
        super().release()


class Blocker:
    """A fake module whose synchronous validator blocks until ``release`` is set."""

    def __init__(self, error=None):
        self.started = threading.Event()
        self.release = threading.Event()
        self.ended = threading.Event()
        self.error = error
        self.module = fake_module("blocker", self._validate)

    def _validate(self, target):
        self.started.set()
        self.release.wait(10)
        self.ended.set()
        if self.error:
            raise self.error
        return Result.available()


def fake_module(name, validate):
    module = types.ModuleType(f"fake.{name}")
    module.__file__ = f"<in-memory>/fake/{name}.py"
    # Only plain functions are recognised as validators, not bound methods
    setattr(module, f"validate_{name}", lambda target: validate(target))
    return module


def set_module_timeout(monkeypatch, orch, seconds):
    # The orchestrators add 10 seconds to the request timeout
    monkeypatch.setattr(orch, "get_global_timeout", lambda: seconds - 10.0)


def worker(orch, module, sem):
    return orch._async_worker(module, "target", sem, ScanConfig())


@pytest.fixture
def executor(monkeypatch):
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
    monkeypatch.setattr(orchestrator, "_shared_executor", pool)
    yield pool
    pool.shutdown(wait=True)


@pytest.fixture
def blocker():
    b = Blocker()
    yield b
    b.release.set()


async def join(executor):
    """Wait until every thread has ended and the loop has seen it."""
    await asyncio.to_thread(executor.shutdown)
    await asyncio.sleep(0)


@both_orchestrators
def test_timed_out_validator_keeps_its_slot_until_it_ends(monkeypatch, executor, blocker, orch):
    set_module_timeout(monkeypatch, orch, 0.3)
    ended_before_next = []

    def validate_next(target):
        ended_before_next.append(blocker.ended.is_set())
        return Result.available()

    async def scan():
        sem = CountingSemaphore(1)
        timed_out = await worker(orch, blocker.module, sem)
        assert "timed out" in str(timed_out.reason)
        assert sem.locked(), "slot given back while the validator is still running"

        following = asyncio.create_task(worker(orch, fake_module("next", validate_next), sem))
        await asyncio.sleep(0)
        blocker.release.set()
        assert (await following).to_number() == 1

        # Past the point where the slot would have been given back anyway
        await asyncio.sleep(0.4)
        assert sem.releases == 2, "one release per validator"

    asyncio.run(scan())
    assert ended_before_next == [True]


@both_orchestrators
def test_slot_of_a_validator_that_never_ends_is_given_back_once(
    monkeypatch, executor, blocker, orch
):
    set_module_timeout(monkeypatch, orch, 0.2)

    async def scan():
        sem = CountingSemaphore(1)
        await worker(orch, blocker.module, sem)
        assert sem.locked(), "slot given back while the validator is still running"

        await asyncio.wait_for(sem.acquire(), 5)
        assert not blocker.ended.is_set()

        blocker.release.set()
        await join(executor)
        assert sem.releases == 1

    asyncio.run(scan())


@both_orchestrators
def test_cancelled_validator_keeps_its_slot_until_it_ends(executor, blocker, orch):
    # Default timeout (25s), so only the end of the thread can give the slot back
    async def scan():
        sem = CountingSemaphore(1)
        task = asyncio.create_task(worker(orch, blocker.module, sem))
        assert await asyncio.to_thread(blocker.started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert sem.locked(), "slot given back while the validator is still running"

        blocker.release.set()
        await asyncio.wait_for(sem.acquire(), 5)
        await join(executor)
        assert sem.releases == 1

    asyncio.run(scan())


@both_orchestrators
@pytest.mark.parametrize("error", [None, ValueError("late failure")], ids=["returns", "raises"])
def test_validator_that_outlives_the_scan_is_silent_and_not_waited_for(monkeypatch, caplog, executor, orch, error):
    set_module_timeout(monkeypatch, orch, 0.1)
    thread_errors = []
    monkeypatch.setattr(threading, "excepthook", thread_errors.append)
    blocker = Blocker(error)
    try:
        results = asyncio.run(orch._run_batch([blocker.module], "target", ScanConfig()))
        assert not blocker.ended.is_set(), "the scan waited for the validator"
    finally:
        blocker.release.set()
    assert "timed out" in str(results[0].reason)

    executor.shutdown(wait=True)
    gc.collect()  # "exception was never retrieved" is logged on collection
    assert blocker.ended.is_set()
    assert caplog.records == []
    assert thread_errors == []


# The tests below guard against mistakes in holding the slot: a stalled scan, a slot
# given back twice or never.


@both_orchestrators
def test_validator_that_never_ends_does_not_stall_the_scan(monkeypatch, executor, blocker, orch):
    set_module_timeout(monkeypatch, orch, 0.1)
    quick = fake_module("quick", lambda target: Result.available())

    async def scan():
        batch = orch._run_batch(
            [blocker.module, quick], "target", ScanConfig(), sem=asyncio.Semaphore(1)
        )
        return await asyncio.wait_for(batch, 5)

    timed_out, answered = sorted(asyncio.run(scan()), key=lambda r: -r.to_number())
    assert not blocker.ended.is_set()
    assert "timed out" in str(timed_out.reason)
    assert answered.to_number() == 1


@both_orchestrators
@pytest.mark.parametrize("error", [None, ValueError("failed")], ids=["success", "error"])
def test_finished_validator_gives_its_slot_back_once(executor, orch, error):
    blocker = Blocker(error)
    blocker.release.set()

    async def scan():
        sem = CountingSemaphore(1)
        result = await worker(orch, blocker.module, sem)
        assert result.to_number() == (2 if error else 1)
        assert not sem.locked()
        await join(executor)
        assert sem.releases == 1

    asyncio.run(scan())


def test_validator_cancelled_in_the_queue_never_starts(monkeypatch, blocker):
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    monkeypatch.setattr(orchestrator, "_shared_executor", pool)
    pool.submit(blocker.module.validate_blocker, "target")
    assert blocker.started.wait(5)
    queued = Blocker()

    async def scan():
        sem = CountingSemaphore(1)
        task = asyncio.create_task(worker(orchestrator, queued.module, sem))
        for _ in range(5):  # let the task reach the full executor
            await asyncio.sleep(0)
        assert pool._work_queue.qsize() == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not sem.locked()

        blocker.release.set()
        await join(pool)
        assert sem.releases == 1

    asyncio.run(scan())
    assert not queued.started.is_set()
