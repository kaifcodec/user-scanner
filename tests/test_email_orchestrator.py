def test_set_concurrency():
    import pytest
    from user_scanner.core.email_orchestrator import set_concurrency
    import user_scanner.core.email_orchestrator as email_orchestrator
    
    original_max = email_orchestrator.MAX_CONCURRENT_REQUESTS
    try:
        set_concurrency(5)
        assert email_orchestrator.MAX_CONCURRENT_REQUESTS == 5

        set_concurrency(1)
        assert email_orchestrator.MAX_CONCURRENT_REQUESTS == 1

        with pytest.raises(ValueError, match="Concurrency must be at least 1"):
            set_concurrency(0)

        with pytest.raises(ValueError, match="Concurrency must be at least 1"):
            set_concurrency(-5)
    finally:
        set_concurrency(original_max)


def test_run_email_batch_multiple_categories_grouped(capsys, monkeypatch):
    import types
    from user_scanner.core import email_orchestrator
    from user_scanner.core.helpers import ScanConfig
    from user_scanner.core.result import Result

    mod1 = types.ModuleType("cat_a.site1")
    mod1.__file__ = "/path/to/email_scan/cat_a/site1.py"

    async def val1(e):
        return Result.taken(username=e)

    setattr(mod1, "validate_site1", val1)

    mod2 = types.ModuleType("cat_b.site2")
    mod2.__file__ = "/path/to/email_scan/cat_b/site2.py"

    async def val2(e):
        return Result.taken(username=e)

    setattr(mod2, "validate_site2", val2)

    mod3 = types.ModuleType("cat_a.site3")
    mod3.__file__ = "/path/to/email_scan/cat_a/site3.py"

    async def val3(e):
        return Result.taken(username=e)

    setattr(mod3, "validate_site3", val3)

    monkeypatch.setattr(email_orchestrator, "find_category", lambda m: m.__name__.split(".")[0].capitalize())
    monkeypatch.setattr(email_orchestrator, "get_site_name", lambda m: m.__name__.split(".")[-1].capitalize())

    results = email_orchestrator.run_email_module_batch([mod1, mod2, mod3], "alice@example.com", ScanConfig(show_all=True))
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


def test_set_concurrency_has_a_maximum():
    import pytest
    import user_scanner.core.email_orchestrator as email_orchestrator

    original = email_orchestrator.MAX_CONCURRENT_REQUESTS
    try:
        email_orchestrator.set_concurrency(500)
        assert email_orchestrator.MAX_CONCURRENT_REQUESTS == 500
        for value in [501, 10**18, True]:
            with pytest.raises(ValueError):
                email_orchestrator.set_concurrency(value)
        assert email_orchestrator.MAX_CONCURRENT_REQUESTS == 500
    finally:
        email_orchestrator.set_concurrency(original)


def test_run_email_batch_passes_allow_loud_from_config_not_argv(monkeypatch):
    import sys
    import types
    from user_scanner.core import email_orchestrator
    from user_scanner.core.helpers import ScanConfig
    from user_scanner.core.result import Result

    seen = {}

    async def val_async(e, allow_loud=False):
        seen["async"] = allow_loud
        return Result.taken(username=e)

    def val_sync(e, allow_loud=False):
        seen["sync"] = allow_loud
        return Result.taken(username=e)

    async def val_plain(e):
        seen["plain"] = True
        return Result.taken(username=e)

    modules = []
    for name, func in (("site1", val_async), ("site2", val_sync), ("site3", val_plain)):
        mod = types.ModuleType(f"cat_a.{name}")
        mod.__file__ = f"/path/to/email_scan/cat_a/{name}.py"
        setattr(mod, f"validate_{name}", func)
        modules.append(mod)

    monkeypatch.setattr(email_orchestrator, "find_category", lambda m: "Cat_a")
    monkeypatch.setattr(email_orchestrator, "get_site_name", lambda m: m.__name__.split(".")[-1].capitalize())

    # The scan policy decides, whatever the host process was started with
    monkeypatch.setattr(sys, "argv", ["host"])
    email_orchestrator.run_email_module_batch(modules, "alice@example.com", ScanConfig(allow_loud=True))
    assert seen == {"async": True, "sync": True, "plain": True}

    seen.clear()
    monkeypatch.setattr(sys, "argv", ["host", "--allow-loud"])
    email_orchestrator.run_email_module_batch(modules, "alice@example.com", ScanConfig())
    assert seen == {"async": False, "sync": False, "plain": True}


def test_import_email_orchestrator_does_not_monkeypatch_httpx():
    import importlib
    import httpx
    from user_scanner.core import email_orchestrator

    orig_async_init = httpx.AsyncClient.__init__
    orig_sync_init = httpx.Client.__init__

    reloaded = importlib.reload(email_orchestrator)

    assert reloaded is email_orchestrator
    assert httpx.AsyncClient.__init__ is orig_async_init
    assert httpx.Client.__init__ is orig_sync_init
    assert not hasattr(email_orchestrator, "_patched_async_client_init")
    assert not hasattr(email_orchestrator, "_patched_client_init")


def test_unrelated_httpx_clients_do_not_inherit_scanner_proxy_or_timeout(monkeypatch):
    import types
    import httpx
    from user_scanner.core import email_orchestrator, helpers
    from user_scanner.core.result import Result

    observed = {}
    orig_async_client = httpx.AsyncClient

    def spy_async_client(**kwargs):
        observed.setdefault("factory_calls", []).append(dict(kwargs))
        return orig_async_client(**kwargs)

    monkeypatch.setattr(email_orchestrator.httpx, "AsyncClient", spy_async_client)
    monkeypatch.setattr(helpers.httpx, "AsyncClient", spy_async_client)

    mod_explicit = types.ModuleType("cat_a.explicit_site")
    mod_explicit.__file__ = "/path/to/email_scan/cat_a/explicit_site.py"

    async def validate_explicit_site(email, client_factory):
        async with client_factory(timeout=15.0) as client:
            observed["explicit_timeout"] = client.timeout
            observed["explicit_mounts"] = len(client._mounts)
        # Unrelated HTTPX clients created during an active scan must stay isolated.
        async with orig_async_client() as unrelated_async:
            observed["unrelated_async_timeout"] = unrelated_async.timeout
            observed["unrelated_async_mounts"] = len(unrelated_async._mounts)
        with httpx.Client() as unrelated_sync:
            observed["unrelated_sync_timeout"] = unrelated_sync.timeout
            observed["unrelated_sync_mounts"] = len(unrelated_sync._mounts)
        return Result.available(username=email)

    setattr(mod_explicit, "validate_explicit_site", validate_explicit_site)

    mod_helper = types.ModuleType("cat_a.helper_site")
    mod_helper.__file__ = "/path/to/email_scan/cat_a/helper_site.py"

    async def validate_helper_site(email):
        async with helpers.create_async_client(timeout=15.0) as client:
            observed["helper_timeout"] = client.timeout
            observed["helper_mounts"] = len(client._mounts)
        return Result.available(username=email)

    setattr(mod_helper, "validate_helper_site", validate_helper_site)

    monkeypatch.setattr(email_orchestrator, "find_category", lambda m: "Cat_a")
    monkeypatch.setattr(email_orchestrator, "get_site_name", lambda m: m.__name__.split(".")[-1])

    helpers.set_proxy_manager(proxies=["http://127.0.0.1:8888"])
    helpers.set_global_timeout(3.5)
    try:
        results = email_orchestrator.run_email_module_batch(
            [mod_explicit, mod_helper],
            "alice@example.com",
            helpers.ScanConfig(timeout=4.2),
        )
        assert len(results) == 2

        # Standalone helper call outside orchestrator still honors configured proxy/timeout.
        async def _standalone():
            async with helpers.create_async_client(timeout=15.0) as client:
                observed["standalone_timeout"] = client.timeout
                observed["standalone_mounts"] = len(client._mounts)

        import asyncio
        asyncio.run(_standalone())
    finally:
        helpers.set_proxy_manager(proxies=None)
        helpers.set_global_timeout(None)

    assert observed["explicit_timeout"] == httpx.Timeout(4.2)
    assert observed["explicit_mounts"] == 1
    assert observed["helper_timeout"] == httpx.Timeout(4.2)
    assert observed["helper_mounts"] == 1
    assert observed["standalone_timeout"] == httpx.Timeout(3.5)
    assert observed["standalone_mounts"] == 1
    assert observed["unrelated_async_timeout"] == httpx.Timeout(5.0)
    assert observed["unrelated_async_mounts"] == 0
    assert observed["unrelated_sync_timeout"] == httpx.Timeout(5.0)
    assert observed["unrelated_sync_mounts"] == 0
    assert [c["proxy"] for c in observed["factory_calls"]] == [
        "http://127.0.0.1:8888",
        "http://127.0.0.1:8888",
        "http://127.0.0.1:8888",
    ]


def test_real_email_module_and_full_batch_receive_proxy_without_monkeypatch(monkeypatch):
    import httpx
    from user_scanner.core import email_orchestrator, helpers
    from user_scanner.core.result import Status
    from user_scanner.email_scan.dev import codecademy

    seen_calls = []
    orig_async_client = httpx.AsyncClient

    def mock_transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/register":
            return httpx.Response(200, text='<meta name="csrf-token" content="abc123">')
        return httpx.Response(400, text="Email has already been taken")

    def spy_async_client(**kwargs):
        seen_calls.append(dict(kwargs))
        # Build a real AsyncClient to validate proxy/timeout kwargs, then swap transport for offline testing.
        client = orig_async_client(**kwargs)
        seen_calls[-1]["mounts_count"] = len(client._mounts)
        client._transport = httpx.MockTransport(mock_transport_handler)
        client._mounts = {}
        return client

    monkeypatch.setattr(email_orchestrator.httpx, "AsyncClient", spy_async_client)
    monkeypatch.setattr(
        email_orchestrator,
        "load_categories",
        lambda is_email, no_nsfw: {"dev": codecademy.__file__},
    )
    monkeypatch.setattr(email_orchestrator, "load_modules", lambda path: [codecademy])

    helpers.set_proxy_manager(proxies=["http://127.0.0.1:9999"])
    try:
        results = email_orchestrator.run_email_full_batch(
            "alice@example.com",
            helpers.ScanConfig(timeout=6.0),
        )
    finally:
        helpers.set_proxy_manager(proxies=None)

    assert len(results) == 1
    assert results[0].status == Status.TAKEN
    assert seen_calls == [
        {
            "timeout": 6.0,
            "follow_redirects": True,
            "proxy": "http://127.0.0.1:9999",
            "mounts_count": 1,
        }
    ]


def test_hudson_scan_uses_configured_proxy_and_timeout_without_monkeypatch(monkeypatch):
    import httpx
    from user_scanner.core import helpers, hudson

    seen_calls = []
    orig_client = httpx.Client

    def spy_sync_client(**kwargs):
        seen_calls.append(dict(kwargs))
        client = orig_client(**kwargs)
        seen_calls[-1]["mounts_count"] = len(client._mounts)
        client._transport = httpx.MockTransport(lambda req: httpx.Response(404))
        client._mounts = {}
        return client

    monkeypatch.setattr(helpers.httpx, "Client", spy_sync_client)
    monkeypatch.setattr(hudson, "check_hudson_permission", lambda target: True)

    helpers.set_proxy_manager(proxies=["http://127.0.0.1:7777"])
    helpers.set_global_timeout(4.5)
    try:
        hudson.run_hudson_scan("alice", is_email=False)
    finally:
        helpers.set_proxy_manager(proxies=None)
        helpers.set_global_timeout(None)

    assert seen_calls == [
        {
            "timeout": 4.5,
            "proxy": "http://127.0.0.1:7777",
            "mounts_count": 1,
        }
    ]
