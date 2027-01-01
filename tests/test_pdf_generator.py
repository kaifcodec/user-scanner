import contextlib

import pytest
from user_scanner.core.result import Result
from user_scanner.core.formatter import into_pdf
from user_scanner.core.pdf_generator import generate_pdf_report, REPORTLAB_AVAILABLE


@pytest.mark.skipif(not REPORTLAB_AVAILABLE, reason="ReportLab not installed")
def test_generate_pdf_report_basic():
    results = [
        Result.taken(
            site_name="GitHub",
            category="Dev",
            url="https://github.com/testuser",
            extra={
                "name": "Test User",
                "bio": "Open Source Developer",
                "followers": "100",
                "avatar": "https://avatars.githubusercontent.com/u/1?v=4",
            },
        ),
        Result.available(site_name="Twitter", category="Social", url="https://twitter.com/testuser"),
    ]

    pdf_bytes = generate_pdf_report(
        target="testuser",
        scan_type="Username",
        results=results,
        total_modules=2,
        include_media=True,
        version="1.4.1.9",
    )

    assert isinstance(pdf_bytes, bytes)
    assert len(pdf_bytes) > 0
    assert pdf_bytes.startswith(b"%PDF-")


@pytest.mark.skipif(not REPORTLAB_AVAILABLE, reason="ReportLab not installed")
def test_formatter_into_pdf():
    results = [
        Result.taken(
            site_name="GitHub",
            category="Dev",
            url="https://github.com/testuser",
            extra={"name": "Test User"},
        )
    ]

    pdf_bytes = into_pdf(
        results=results,
        target="testuser@gmail.com",
        scan_type="Email",
        total_modules=10,
        include_media=False,
        version="1.4.1.9",
    )

    assert isinstance(pdf_bytes, bytes)
    assert pdf_bytes.startswith(b"%PDF-")


@pytest.mark.skipif(not REPORTLAB_AVAILABLE, reason="ReportLab not installed")
def test_generate_pdf_report_ampersand_url():
    results = [
        Result.taken(
            site_name="Snapchat",
            category="Social",
            url="https://app.snapchat.com/web/deeplink/snapcode?username=asdfg&type=SVG&bitmoji=enable",
            extra={
                "snapcode": "https://app.snapchat.com/web/deeplink/snapcode?username=asdfg&type=SVG&bitmoji=enable"
            },
        )
    ]

    pdf_bytes = generate_pdf_report(
        target="asdfg",
        scan_type="Username",
        results=results,
        total_modules=1,
        include_media=False,
        version="1.4.1.9",
    )

    assert isinstance(pdf_bytes, bytes)
    assert pdf_bytes.startswith(b"%PDF-")


def test_pdf_no_reportlab_import_error(monkeypatch):
    import user_scanner.core.pdf_generator as pdf_gen

    monkeypatch.setattr(pdf_gen, "REPORTLAB_AVAILABLE", False)

    with pytest.raises(ImportError) as exc_info:
        generate_pdf_report("target", "Username", [])

    assert "ReportLab is required for PDF generation" in str(exc_info.value)


def test_fetch_and_resize_image_routes_through_proxy(monkeypatch):
    import httpx
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager, set_global_timeout
    from user_scanner.core.pdf_generator import fetch_and_resize_image

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    recorded_kwargs = {}

    class DummyClient:
        def __init__(self, **kwargs):
            recorded_kwargs.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def stream(self, method, url, **kwargs):
            return contextlib.nullcontext(httpx.Response(404))

    monkeypatch.setattr(httpx, "Client", DummyClient)

    try:
        set_proxy_manager(proxies=["http://10.0.0.1:8080"])
        set_global_timeout(7.5)

        res = fetch_and_resize_image("https://8.8.8.8/avatar.png")
        assert res is None
        assert recorded_kwargs.get("proxy") == "http://10.0.0.1:8080"
        assert recorded_kwargs.get("timeout") == 7.5
        assert recorded_kwargs.get("trust_env") is False
    finally:
        set_proxy_manager(proxies=None)
        set_global_timeout(None)


def test_fetch_and_resize_image_no_proxy(monkeypatch):
    import httpx
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager, set_global_timeout
    from user_scanner.core.pdf_generator import fetch_and_resize_image

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    recorded_kwargs = {}

    class DummyClient:
        def __init__(self, **kwargs):
            recorded_kwargs.update(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def stream(self, method, url, **kwargs):
            return contextlib.nullcontext(httpx.Response(404))

    monkeypatch.setattr(httpx, "Client", DummyClient)

    set_proxy_manager(proxies=None)
    set_global_timeout(None)

    res = fetch_and_resize_image("https://8.8.8.8/avatar.png")
    assert res is None
    assert recorded_kwargs.get("proxy") is None
    assert isinstance(recorded_kwargs.get("transport"), pdf_gen._PinnedMediaTransport)
    assert recorded_kwargs.get("timeout") == 5.0
    assert recorded_kwargs.get("trust_env") is False


def test_fetch_and_resize_image_proxy_failure_returns_none(monkeypatch):
    import httpx
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager
    from user_scanner.core.pdf_generator import fetch_and_resize_image

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)

    class FailingClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def stream(self, method, url, **kwargs):
            raise httpx.ProxyError("Proxy connection refused")

    monkeypatch.setattr(httpx, "Client", FailingClient)

    try:
        set_proxy_manager(proxies=["http://10.0.0.1:8080"])
        res = fetch_and_resize_image("https://8.8.8.8/avatar.png")
        assert res is None
    finally:
        set_proxy_manager(proxies=None)


@pytest.mark.parametrize(
    "unsafe_url",
    [
        "http://127.0.0.1/avatar.png",
        "http://localhost/avatar.png",
        "http://localhost./avatar.png",
        "http://sub.localhost/avatar.png",
        "http://[::1]/avatar.png",
        "http://[::ffff:127.0.0.1]/avatar.png",
        "http://[64:ff9b::169.254.169.254]/latest/meta-data/",
        "http://[2002:7f00:0001::1]/avatar.png",
        "http://10.0.0.1/avatar.png",
        "http://100.64.0.1/avatar.png",
        "http://192.168.1.1/avatar.png",
        "http://172.16.0.1/avatar.png",
        "http://169.254.169.254/latest/meta-data/",
        "http://0.0.0.0/avatar.png",
        "http://2130706433/avatar.png",
        "http://0x7f000001/avatar.png",
        "http://0177.0.0.1/avatar.png",
        "http://127.1/avatar.png",
        "http://8.8.8.8@127.0.0.1/avatar.png",
        "http://user:pass@8.8.8.8/avatar.png",
        "http://8.8.8.8/avatar.png\r\nX-Test: 1",
        "file:///etc/passwd",
        "ftp://example.com/avatar.png",
        "gopher://127.0.0.1:70/",
        "javascript:alert(1)",
    ],
)
def test_is_safe_media_url_rejects_unsafe_destinations(unsafe_url):
    from user_scanner.core.pdf_generator import is_safe_media_url

    assert is_safe_media_url(unsafe_url) is False


@pytest.mark.parametrize(
    "safe_url",
    [
        "http://8.8.8.8/avatar.png",
        "http://1.1.1.1/avatar.png",
        "https://8.8.8.8/avatar.png",
    ],
)
def test_is_safe_media_url_accepts_public_ips(safe_url):
    from user_scanner.core.pdf_generator import is_safe_media_url

    assert is_safe_media_url(safe_url) is True


def test_fetch_and_resize_image_rejects_loopback(monkeypatch):
    import user_scanner.core.pdf_generator as pdf_gen

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    res = pdf_gen.fetch_and_resize_image("http://127.0.0.1:8080/avatar.png")
    assert res is None


def test_fetch_and_resize_image_rejects_redirect_to_private(monkeypatch):
    from unittest.mock import MagicMock
    import user_scanner.core.pdf_generator as pdf_gen

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    seen_targets = []

    def mock_hop(target, **kwargs):
        seen_targets.append(target.url)
        resp = MagicMock()
        resp.is_redirect = True
        resp.status_code = 302
        resp.headers = {"Location": "http://127.0.0.1:9000/internal-pfp"}
        return resp

    monkeypatch.setattr(pdf_gen, "_fetch_validated_hop", mock_hop)

    res = pdf_gen.fetch_and_resize_image("http://8.8.8.8/avatar.png")
    assert res is None
    assert seen_targets == ["http://8.8.8.8/avatar.png"]


def test_fetch_and_resize_image_follows_safe_redirect(monkeypatch):
    from unittest.mock import MagicMock
    import user_scanner.core.pdf_generator as pdf_gen

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    urls_requested = []

    def mock_hop(target, **kwargs):
        urls_requested.append(target.url)
        resp = MagicMock()
        if target.url == "http://8.8.8.8/initial":
            resp.is_redirect = True
            resp.status_code = 302
            resp.headers = {"Location": "http://1.1.1.1/final.png"}
        else:
            resp.is_redirect = False
            resp.status_code = 404
        return resp

    monkeypatch.setattr(pdf_gen, "_fetch_validated_hop", mock_hop)

    res = pdf_gen.fetch_and_resize_image("http://8.8.8.8/initial")
    assert res is None
    assert urls_requested == ["http://8.8.8.8/initial", "http://1.1.1.1/final.png"]


def test_fetch_and_resize_image_without_pil_returns_none(monkeypatch):
    import user_scanner.core.pdf_generator as pdf_gen

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", False)
    assert pdf_gen.fetch_and_resize_image("https://8.8.8.8/avatar.png") is None


def test_dns_rebinding_cannot_redirect_socket_to_loopback_and_preserves_host_and_sni(monkeypatch):
    import socket
    import httpcore
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    set_proxy_manager(proxies=None)

    # Deterministic DNS rebinding resolver: first lookup returns a public IP,
    # any subsequent lookup rebinds to loopback 127.0.0.1.
    resolve_calls = []

    def rebinding_getaddrinfo(host, port, *args, **kwargs):
        resolve_calls.append((host, port))
        ip = "93.184.216.34" if len(resolve_calls) == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port or 443))]

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_getaddrinfo)

    dialed = []
    tls_snis = []
    sent_raw = []

    class FakeStream(httpcore.NetworkStream):
        def __init__(self, peer_ip: str):
            self._peer_ip = peer_ip
            self._response = b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"

        def read(self, max_bytes: int, timeout=None) -> bytes:
            chunk, self._response = self._response[:max_bytes], self._response[max_bytes:]
            return chunk

        def write(self, buffer: bytes, timeout=None) -> None:
            sent_raw.append(bytes(buffer))

        def close(self) -> None:
            return None

        def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            tls_snis.append(server_hostname)
            return self

        def get_extra_info(self, info: str):
            if info == "socket":
                class _FakeSock:
                    def getpeername(inner_self):
                        return (self._peer_ip, 443)

                return _FakeSock()
            return None

    def fake_connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        dialed.append((host, port))
        return FakeStream(host)

    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", fake_connect_tcp)

    res = pdf_gen.fetch_and_resize_image("https://rebind.example/avatar.png")
    assert res is None
    # DNS was resolved strictly once; the rebound second answer (127.0.0.1) was never queried or dialed.
    assert len(resolve_calls) == 1
    assert dialed == [("93.184.216.34", 443)]
    # TLS SNI and HTTP Host header still carry the original hostname.
    assert tls_snis == ["rebind.example"]
    wire_request = b"".join(sent_raw).decode("latin1")
    assert "Host: rebind.example\r\n" in wire_request


def test_pinned_backend_enforces_real_socket_peer_ip(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import httpcore
    import user_scanner.core.pdf_generator as pdf_gen

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Even if super().connect_tcp somehow connected to a loopback socket,
        # _PinnedSafeBackend inspects sock.getpeername() and rejects it before any HTTP write.
        orig_connect = httpcore.SyncBackend.connect_tcp

        def hijack_to_loopback(self, host, port, *args, **kwargs):
            return orig_connect(self, "127.0.0.1", server.server_port, *args, **kwargs)

        monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", hijack_to_loopback)

        backend = pdf_gen._PinnedSafeBackend(
            expected_host="public.example",
            expected_port=80,
            pinned_ips=("93.184.216.34",),
            is_ip_literal=False,
        )
        with pytest.raises(httpcore.ConnectError, match="unsafe media socket peer"):
            backend.connect_tcp("public.example", 80, timeout=2.0)
        assert seen == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_proxy_refuses_hostname_media_preventing_proxy_resolution_mismatch(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import socket
    import threading
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)

    secret_hits = []
    proxy_hits = []

    class SecretHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            secret_hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"secret")

        def log_message(self, *args):
            pass

    class EvilSplitHorizonProxy(BaseHTTPRequestHandler):
        def do_GET(self):
            proxy_hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def do_CONNECT(self):
            proxy_hits.append(self.path)
            self.send_response(502)
            self.end_headers()

        def log_message(self, *args):
            pass

    secret_srv = ThreadingHTTPServer(("127.0.0.1", 0), SecretHandler)
    proxy_srv = ThreadingHTTPServer(("127.0.0.1", 0), EvilSplitHorizonProxy)
    t1 = threading.Thread(target=secret_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()

    # Even if local DNS would resolve rebind.example to a public IP, proxied
    # hostname media is rejected before any local DNS lookup (preventing both
    # proxy-resolution mismatch and local DNS leaks past socks5h proxies).
    dns_calls = []

    def tracking_getaddrinfo(host, port, *a, **kw):
        dns_calls.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port or 80))]

    monkeypatch.setattr(socket, "getaddrinfo", tracking_getaddrinfo)

    try:
        set_proxy_manager(proxies=[f"http://127.0.0.1:{proxy_srv.server_port}"])
        res = pdf_gen.fetch_and_resize_image(
            f"http://rebind.example:{secret_srv.server_port}/avatar.png"
        )
        assert res is None
        assert dns_calls == []
        assert proxy_hits == []
        assert secret_hits == []
    finally:
        set_proxy_manager(proxies=None)
        secret_srv.shutdown()
        secret_srv.server_close()
        proxy_srv.shutdown()
        proxy_srv.server_close()
        t1.join()
        t2.join()


def test_ambient_env_proxy_is_ignored_for_media_fetches(monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    set_proxy_manager(proxies=None)
    proxy_hits = []

    class EnvProxy(BaseHTTPRequestHandler):
        def do_GET(self):
            proxy_hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    proxy_srv = ThreadingHTTPServer(("127.0.0.1", 0), EnvProxy)
    t = threading.Thread(target=proxy_srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy_srv.server_port}")
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy_srv.server_port}")
        # Even with HTTP_PROXY set, an unsafe destination is blocked and the env proxy is never contacted.
        assert pdf_gen.fetch_and_resize_image("http://127.0.0.1/secret.png") is None
        assert proxy_hits == []
    finally:
        proxy_srv.shutdown()
        proxy_srv.server_close()
        t.join()


def test_svg_external_references_are_rejected_before_svglib():
    import user_scanner.core.pdf_generator as pdf_gen

    safe_svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10" fill="#fff"/></svg>'
    assert pdf_gen._is_safe_svg_bytes(safe_svg) is True

    malicious_svgs = [
        b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"><image xlink:href="http://127.0.0.1:9999/ssrf" width="10" height="10"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><image href="file:///etc/passwd" width="10" height="10"/></svg>',
        b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "http://127.0.0.1/xxe">]><svg>&xxe;</svg>',
        b'<?xml-stylesheet type="text/css" href="http://127.0.0.1/a.css"?><svg xmlns="http://www.w3.org/2000/svg"/>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><use href="http://169.254.169.254/latest/meta-data/"/></svg>',
        b'<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(http://127.0.0.1/x)"/></svg>',
    ]
    for payload in malicious_svgs:
        assert pdf_gen._is_safe_svg_bytes(payload) is False


def test_pinned_media_transport_uses_httpx_ssl_context(monkeypatch):
    import httpcore
    import httpx
    import user_scanner.core.pdf_generator as pdf_gen

    sentinel_ctx = object()
    captured = {}

    class DummyPool:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def close(self):
            return None

    monkeypatch.setattr(httpx, "create_ssl_context", lambda: sentinel_ctx)
    monkeypatch.setattr(httpcore, "ConnectionPool", DummyPool)

    target = pdf_gen._ValidatedMediaTarget(
        url="https://93.184.216.34/avatar.png",
        scheme="https",
        hostname="93.184.216.34",
        port=443,
        ips=("93.184.216.34",),
        is_ip_literal=True,
    )
    pdf_gen._PinnedMediaTransport(target)
    assert captured.get("ssl_context") is sentinel_ctx


def test_download_images_parallel_warns_once_for_proxied_hostnames(monkeypatch, capsys):
    from unittest.mock import MagicMock
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    monkeypatch.setattr(pdf_gen, "RICH_AVAILABLE", False)

    def mock_hop(target, **kwargs):
        resp = MagicMock()
        resp.is_redirect = True
        resp.status_code = 302
        resp.headers = {"Location": "https://cdn.example.com/final.png"}
        return resp

    monkeypatch.setattr(pdf_gen, "_fetch_validated_hop", mock_hop)

    try:
        set_proxy_manager(proxies=["http://10.0.0.1:8080"])
        items = [
            ("https://avatars.example.com/one.png", {"site": "A", "slNo": 1}),
            ("https://8.8.8.8/redirect-to-host", {"site": "B", "slNo": 2}),
            ("http://127.0.0.1/loopback.png", {"site": "C", "slNo": 3}),
            ("http://127.1/alt.png", {"site": "D", "slNo": 4}),
        ]
        result = pdf_gen.download_images_parallel(items)
        assert all(v is None for v in result.values())
        err = capsys.readouterr().err
        assert err.count("Skipped") == 1
        assert "Skipped 2 profile images because a proxy (-P) is active" in err

        # No warning when Pillow is unavailable.
        monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", False)
        pdf_gen.download_images_parallel(items)
        assert capsys.readouterr().err == ""
    finally:
        set_proxy_manager(proxies=None)


@pytest.mark.skipif(not REPORTLAB_AVAILABLE, reason="ReportLab not installed")
def test_pdf_fetches_loopback_media_and_redirect_blocked():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from PIL import Image as PILImage
    import threading
    import io

    image = io.BytesIO()
    PILImage.new("RGB", (2, 2), "red").save(image, format="PNG")
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/private-image")
                self.end_headers()
            else:
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.end_headers()
                self.wfile.write(image.getvalue())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        result = Result.taken(site_name="Example", username="audit", media={"avatar": base + "/redirect"})
        data = generate_pdf_report("audit", "Username", [result])
        assert data.startswith(b"%PDF-")
        assert seen == []  # Loopback server must NEVER be contacted!
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _record_media_clients(monkeypatch, responses=None):
    """Replace httpx.Client and return the list of (client kwargs, url) it was used with."""
    import httpx
    import user_scanner.core.pdf_generator as pdf_gen

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    monkeypatch.setattr(pdf_gen, "RICH_AVAILABLE", False)
    requests = []

    class RecordingClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def stream(self, method, url, **kwargs):
            requests.append((self.kwargs, url))
            location = (responses or {}).get(url)
            if location is not None:
                return contextlib.nullcontext(
                    httpx.Response(302, headers={"Location": location})
                )
            return contextlib.nullcontext(httpx.Response(404))

    monkeypatch.setattr(httpx, "Client", RecordingClient)
    return pdf_gen, requests


def _public_dns(monkeypatch):
    import socket

    lookups = []

    def fake_getaddrinfo(host, port, *args, **kwargs):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    return lookups


HOSTNAME_MEDIA = [("https://cdn.example.com/a.png", {"site": "A", "slNo": 1})]


def test_pdf_media_proxy_mode_downloads_hostnames_without_local_dns(monkeypatch, capsys):
    from user_scanner.core.helpers import set_proxy_manager

    pdf_gen, requests = _record_media_clients(monkeypatch)
    lookups = _public_dns(monkeypatch)
    try:
        set_proxy_manager(proxies=["socks5h://10.0.0.1:1080"])
        pdf_gen.download_images_parallel(HOSTNAME_MEDIA, proxy_media="proxy")
    finally:
        set_proxy_manager(proxies=None)

    assert [url for _, url in requests] == ["https://cdn.example.com/a.png"]
    assert requests[0][0]["proxy"] == "socks5h://10.0.0.1:1080"
    assert requests[0][0]["trust_env"] is False
    assert lookups == []
    assert capsys.readouterr().err == ""


def test_pdf_media_direct_mode_uses_the_pinned_transport_and_says_so(monkeypatch, capsys):
    from user_scanner.core.helpers import set_proxy_manager

    pdf_gen, requests = _record_media_clients(monkeypatch)
    _public_dns(monkeypatch)
    try:
        set_proxy_manager(proxies=["http://10.0.0.1:8080"])
        pdf_gen.download_images_parallel(HOSTNAME_MEDIA, proxy_media="direct")
    finally:
        set_proxy_manager(proxies=None)

    assert len(requests) == 1
    assert requests[0][0]["proxy"] is None
    assert isinstance(requests[0][0]["transport"], pdf_gen._PinnedMediaTransport)
    assert "your real IP address" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["skip", "proxy", "direct"])
def test_pdf_media_modes_change_nothing_without_a_proxy(monkeypatch, capsys, mode):
    from user_scanner.core.helpers import set_proxy_manager

    pdf_gen, requests = _record_media_clients(monkeypatch)
    _public_dns(monkeypatch)
    set_proxy_manager(proxies=None)
    pdf_gen.download_images_parallel(HOSTNAME_MEDIA, proxy_media=mode)

    assert len(requests) == 1
    assert isinstance(requests[0][0]["transport"], pdf_gen._PinnedMediaTransport)
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("mode", ["proxy", "direct"])
@pytest.mark.parametrize("unsafe_url", ["http://127.0.0.1/a.png", "http://localhost/a.png", "http://127.1/a.png"])
def test_pdf_media_modes_still_block_unsafe_urls_and_redirects(monkeypatch, mode, unsafe_url):
    from user_scanner.core.helpers import set_proxy_manager

    start = "https://cdn.example.com/a.png"
    pdf_gen, requests = _record_media_clients(monkeypatch, responses={start: unsafe_url})
    _public_dns(monkeypatch)
    items = [(start, {"site": "A", "slNo": 1}), (unsafe_url, {"site": "B", "slNo": 2})]
    try:
        set_proxy_manager(proxies=["http://10.0.0.1:8080"])
        result = pdf_gen.download_images_parallel(items, proxy_media=mode)
    finally:
        set_proxy_manager(proxies=None)

    assert [url for _, url in requests] == [start]
    assert all(image is None for image in result.values())


@pytest.mark.parametrize("dot", ["\u3002", "\uff0e", "\uff61"])
@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.169.254", "127.1", "localhost.", "a.localhost"])
def test_pdf_media_proxy_mode_blocks_local_hosts_written_with_unicode_dots(monkeypatch, host, dot):
    from user_scanner.core.helpers import set_proxy_manager

    start = "https://cdn.example.com/a.png"
    unsafe_url = f"http://{host.replace('.', dot)}/a.png"
    pdf_gen, requests = _record_media_clients(monkeypatch, responses={start: unsafe_url})
    items = [(start, {"site": "A", "slNo": 1}), (unsafe_url, {"site": "B", "slNo": 2})]
    try:
        set_proxy_manager(proxies=["http://10.0.0.1:8080"])
        pdf_gen.download_images_parallel(items, proxy_media="proxy")
    finally:
        set_proxy_manager(proxies=None)

    assert [url for _, url in requests] == [start]


@pytest.mark.skipif(not REPORTLAB_AVAILABLE, reason="ReportLab not installed")
def test_pdf_media_mode_must_be_known():
    with pytest.raises(ValueError, match="proxy_media must be one of"):
        generate_pdf_report("audit", "Username", [], proxy_media="tunnel")


def test_pdf_media_flags_are_exclusive(monkeypatch, capsys):
    import sys
    from user_scanner.__main__ import main

    monkeypatch.setattr(sys, "argv", ["user-scanner", "-u", "audit", "--no-pdf-media", "--pdf-media", "direct"])
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 2
    assert "not allowed with argument" in capsys.readouterr().err


def test_pdf_media_proxy_mode_does_not_report_size_rejection_as_proxy_skip(monkeypatch, capsys):
    import httpx
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager

    monkeypatch.setattr(pdf_gen, "PIL_AVAILABLE", True)
    monkeypatch.setattr(pdf_gen, "RICH_AVAILABLE", False)

    class OversizedClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return None

        def stream(self, method, url, **kwargs):
            return contextlib.nullcontext(
                httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=b"x")
            )

    monkeypatch.setattr(httpx, "Client", OversizedClient)
    try:
        set_proxy_manager(proxies=["http://10.0.0.1:8080"])
        result = pdf_gen.download_images_parallel(HOSTNAME_MEDIA, proxy_media="proxy")
    finally:
        set_proxy_manager(proxies=None)

    assert all(image is None for image in result.values())
    assert capsys.readouterr().err == ""


def _serve_media(monkeypatch, handler):
    """Route the pinned media transport to an in-memory httpx handler."""
    import httpx
    import user_scanner.core.pdf_generator as pdf_gen
    from user_scanner.core.helpers import set_proxy_manager

    set_proxy_manager(proxies=None)
    monkeypatch.setattr(pdf_gen, "_PinnedMediaTransport", lambda target: httpx.MockTransport(handler))
    return pdf_gen


def _png(size, mode="RGB"):
    import io

    PILImage = pytest.importorskip("PIL.Image")
    out = io.BytesIO()
    PILImage.new(mode, size).save(out, format="PNG")
    return out.getvalue()


def _fetch(pdf_gen, url="http://8.8.8.8/avatar.png"):
    target = pdf_gen._resolve_safe_media_target(url)
    return pdf_gen._fetch_validated_hop(target, headers={}, timeout=5.0, proxy=None)


@pytest.mark.parametrize("declared_length", [None, "10"])
def test_media_download_stops_at_the_byte_limit(monkeypatch, declared_length):
    import httpx

    sent = []

    def body():
        for _ in range(100):
            sent.append(1)
            yield b"x" * 1000

    headers = {"Content-Length": declared_length} if declared_length else {}
    pdf_gen = _serve_media(monkeypatch, lambda request: httpx.Response(200, headers=headers, content=body()))
    monkeypatch.setattr(pdf_gen, "_MAX_MEDIA_BYTES", 5000)

    assert _fetch(pdf_gen) is None
    assert len(sent) == 6


def test_media_download_stops_at_the_deadline(monkeypatch):
    import httpx

    clock = [0.0]
    sent = []

    def drip():
        for _ in range(100):
            sent.append(1)
            clock[0] += 10
            yield b"x"

    pdf_gen = _serve_media(monkeypatch, lambda request: httpx.Response(200, content=drip()))
    monkeypatch.setattr(pdf_gen.time, "monotonic", lambda: clock[0])

    assert _fetch(pdf_gen) is None
    assert len(sent) == 4


def test_media_download_refuses_compressed_bodies(monkeypatch):
    import gzip
    import httpx

    requested = []

    def handler(request):
        requested.append(request.headers["Accept-Encoding"])
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(gzip.compress(b"x" * 1000)))

    pdf_gen = _serve_media(monkeypatch, handler)

    assert _fetch(pdf_gen) is None
    assert requested == ["identity"]


@pytest.mark.parametrize("status", [302, 500])
def test_media_download_does_not_read_other_bodies(monkeypatch, status):
    import httpx

    def body():
        raise AssertionError("body must not be read")
        yield b""

    headers = {"Location": "http://1.1.1.1/next.png"}
    pdf_gen = _serve_media(monkeypatch, lambda request: httpx.Response(status, headers=headers, content=body()))

    resp = _fetch(pdf_gen)
    assert resp is not None
    assert resp.status_code == status
    assert resp.headers["Location"] == "http://1.1.1.1/next.png"


def test_media_image_over_the_pixel_limit_is_not_decoded(monkeypatch):
    import httpx

    PILImage = pytest.importorskip("PIL.Image")
    png = _png((200, 100), mode="1")
    pdf_gen = _serve_media(monkeypatch, lambda request: httpx.Response(200, content=iter([png])))

    assert pdf_gen.fetch_and_resize_image("http://8.8.8.8/avatar.png") is not None

    decoded = []
    monkeypatch.setattr(pdf_gen, "_MAX_MEDIA_PIXELS", 200 * 100 - 1)
    monkeypatch.setattr(PILImage.Image, "convert", lambda *args, **kwargs: decoded.append(1))
    assert pdf_gen.fetch_and_resize_image("http://8.8.8.8/avatar.png") is None
    assert decoded == []


@pytest.mark.parametrize("image_format", ["EPS", "ICO"])
def test_media_image_in_an_unexpected_format_is_refused(monkeypatch, image_format):
    import io
    import httpx

    PILImage = pytest.importorskip("PIL.Image")
    opened = []
    real_open = PILImage.open

    def spy(fp, *args, **kwargs):
        opened.append(kwargs.get("formats"))
        return real_open(fp, *args, **kwargs)

    out = io.BytesIO()
    PILImage.new("RGB", (32, 32)).save(out, format=image_format)
    pdf_gen = _serve_media(monkeypatch, lambda request: httpx.Response(200, content=iter([out.getvalue()])))
    monkeypatch.setattr(pdf_gen.PILImage, "open", spy)

    assert pdf_gen.fetch_and_resize_image("http://8.8.8.8/avatar.png") is None
    assert "PNG" in opened[0] and image_format not in opened[0]
