import concurrent.futures
from dataclasses import dataclass
import html
import io
import ipaddress
import json
import re
import socket
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Iterator, List, Optional, Tuple, Union
from datetime import datetime

import httpcore
import httpx
from user_scanner.core.helpers import get_global_timeout, get_proxy, get_proxy_count

try:
    from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, MofNCompleteColumn  # type: ignore[import-untyped,import-not-found]
    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False

try:
    from reportlab.lib.pagesizes import A4  # type: ignore[import-untyped,import-not-found]
    from reportlab.lib import colors  # type: ignore[import-untyped,import-not-found]
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle  # type: ignore[import-untyped,import-not-found]
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image as RLImage, KeepTogether  # type: ignore[import-untyped,import-not-found]
    from reportlab.lib.units import inch  # type: ignore[import-untyped,import-not-found]
    REPORTLAB_AVAILABLE = True
except ImportError:
    REPORTLAB_AVAILABLE = False

try:
    from PIL import Image as PILImage  # type: ignore[import-untyped,import-not-found]
    PIL_AVAILABLE = True
    PILImage.init()
    # Pillow would otherwise also try EPS (Ghostscript), or ICO, which is decoded as soon as it is opened.
    _MEDIA_IMAGE_FORMATS = [
        f for f in ("JPEG", "PNG", "GIF", "WEBP", "AVIF", "BMP") if f in PILImage.OPEN
    ]
except ImportError:
    PIL_AVAILABLE = False
    _MEDIA_IMAGE_FORMATS = []

try:
    from svglib.svglib import svg2rlg  # type: ignore[import-untyped,import-not-found]
    SVGLIB_AVAILABLE = True
except ImportError:
    SVGLIB_AVAILABLE = False


IMAGE_HEURISTIC_KEYS = ["avatar", "image", "pfp", "profile_picture", "snapcode"]


def truncate(val: Any, max_length: int = 300) -> str:
    if val is None:
        return ""
    if isinstance(val, (dict, list)):
        try:
            s = json.dumps(val)
        except Exception:
            s = str(val)
    else:
        s = str(val)

    s = "".join([c for c in s if ord(c) < 128])
    if len(s) > max_length:
        return s[:max_length] + "..."
    return s


def clean_metadata(extra: Any) -> List[tuple]:
    if not extra or not isinstance(extra, dict):
        return []
    return [(k, v) for k, v in extra.items() if not any(x in k.lower() for x in IMAGE_HEURISTIC_KEYS)]


_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_USE = ipaddress.IPv6Network("64:ff9b:1::/48")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_SVG_FORBIDDEN_PROLOG_RE = re.compile(
    rb"<!\s*(?:doctype|entity)|<\?\s*xml-stylesheet", re.IGNORECASE
)
_SVG_CSS_URL_RE = re.compile(r"url\(\s*['\"]?([^)'\"\s]+)", re.IGNORECASE)
_SVG_BLOCKED_TAGS = frozenset({"image", "feimage", "script", "foreignobject"})
_ALLOWED_MEDIA_SCHEMES = frozenset({"http", "https"})
_PDF_MEDIA_MODES = ("skip", "proxy", "direct")
_MAX_MEDIA_BYTES = 10 * 1024 * 1024
_MAX_MEDIA_PIXELS = 25_000_000
_MAX_MEDIA_SECONDS = 30.0


def _is_numeric_label(label: str) -> bool:
    """Return True if a hostname label is a decimal, octal, or hex integer."""
    if not label:
        return False
    low = label.lower()
    if low.startswith("0x"):
        return len(low) > 2 and all(ch in "0123456789abcdef" for ch in low[2:])
    return label.isdigit()


def _is_alternate_ip_hostname(hostname: str) -> bool:
    """Reject non-canonical IPv4 encodings (e.g. 2130706433, 0x7f000001, 0177.0.0.1, 127.1)."""
    stripped = hostname.rstrip(".")
    if not stripped:
        return True
    labels = stripped.split(".")
    return all(_is_numeric_label(label) for label in labels)


def is_safe_ip(ip: Union[ipaddress.IPv4Address, ipaddress.IPv6Address]) -> bool:
    """Check if an IP address is a safe, publicly-routable destination."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return is_safe_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return is_safe_ip(ip.sixtofour)
        if ip.teredo is not None:
            server_ip, client_ip = ip.teredo
            return is_safe_ip(server_ip) and is_safe_ip(client_ip)
        if ip in _NAT64_WELL_KNOWN or ip in _NAT64_LOCAL_USE:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            return is_safe_ip(embedded)
    if (
        not ip.is_global
        or ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return False
    return True


@dataclass(frozen=True)
class _ValidatedMediaTarget:
    url: str
    scheme: str
    hostname: str
    port: int
    ips: Tuple[str, ...]
    is_ip_literal: bool


def _resolve_media_target(
    url: str, *, allow_dns: bool = True, remote_dns: bool = False
) -> Tuple[Optional[_ValidatedMediaTarget], bool]:
    """Parse and resolve a media URL once.

    Returns ``(target, skipped_due_to_proxy)``, where the second element is True
    only when a valid hostname URL was skipped because ``allow_dns`` is False.
    With ``remote_dns`` the hostname is left for the proxy to resolve: the target
    has no ``ips``, so it can never be dialed through ``_PinnedMediaTransport``.
    """
    if not url or not isinstance(url, str) or _CONTROL_CHAR_RE.search(url):
        return None, False
    try:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        if scheme not in _ALLOWED_MEDIA_SCHEMES:
            return None, False
        if parsed.username is not None or parsed.password is not None:
            return None, False

        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else 80
        elif not (1 <= port <= 65535):
            return None, False

        raw_hostname = parsed.hostname
        if not raw_hostname:
            return None, False

        hostname = raw_hostname.strip("[]").lower()
        if not hostname or "%" in hostname:
            return None, False

        stripped_host = hostname.rstrip(".")
        if not stripped_host or stripped_host == "localhost" or stripped_host.endswith(".localhost"):
            return None, False

        # Canonical IP literal: validate directly without touching DNS.
        try:
            ip = ipaddress.ip_address(hostname)
            if not is_safe_ip(ip):
                return None, False
            canonical_ip = str(ip)
            return (
                _ValidatedMediaTarget(
                    url=url,
                    scheme=scheme,
                    hostname=canonical_ip,
                    port=port,
                    ips=(canonical_ip,),
                    is_ip_literal=True,
                ),
                False,
            )
        except ValueError:
            pass

        if _is_alternate_ip_hostname(hostname):
            return None, False

        if not allow_dns and not remote_dns:
            return None, True

        ascii_host = stripped_host.encode("idna").decode("ascii")
        if remote_dns:
            # Check the host as httpx will send it: IDNA turns "127\u30020\u30020\u30021" into 127.0.0.1.
            sent_host = httpx.URL(url).raw_host.decode("ascii").rstrip(".")
            if (
                sent_host == "localhost"
                or sent_host.endswith(".localhost")
                or _is_alternate_ip_hostname(sent_host)
            ):
                return None, False
            return (
                _ValidatedMediaTarget(
                    url=url,
                    scheme=scheme,
                    hostname=ascii_host,
                    port=port,
                    ips=(),
                    is_ip_literal=False,
                ),
                False,
            )

        addrinfo = socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
        if not addrinfo:
            return None, False

        validated_ips: List[str] = []
        seen_ips: set[str] = set()
        for entry in addrinfo:
            sockaddr = entry[4]
            ip_str = str(sockaddr[0]).split("%")[0]
            ip = ipaddress.ip_address(ip_str)
            if not is_safe_ip(ip):
                return None, False
            canonical = str(ip)
            if canonical not in seen_ips:
                seen_ips.add(canonical)
                validated_ips.append(canonical)

        if not validated_ips:
            return None, False

        return (
            _ValidatedMediaTarget(
                url=url,
                scheme=scheme,
                hostname=ascii_host,
                port=port,
                ips=tuple(validated_ips),
                is_ip_literal=False,
            ),
            False,
        )
    except Exception:
        return None, False


def _resolve_safe_media_target(
    url: str, *, allow_dns: bool = True
) -> Optional[_ValidatedMediaTarget]:
    """Parse and resolve a media URL once, returning validated public IP(s) or None."""
    target, _ = _resolve_media_target(url, allow_dns=allow_dns)
    return target


def is_safe_media_url(url: str) -> bool:
    """Validate that a URL uses HTTP/HTTPS and resolves exclusively to safe public IPs."""
    return _resolve_safe_media_target(url) is not None


class _PinnedSafeBackend(httpcore.SyncBackend):
    """Network backend that dials only pre-validated public IPs and verifies the socket peer."""

    def __init__(
        self,
        expected_host: str,
        expected_port: int,
        pinned_ips: Tuple[str, ...],
        is_ip_literal: bool,
    ) -> None:
        super().__init__()
        self._expected_host = expected_host.strip("[]").rstrip(".").lower()
        self._expected_port = expected_port
        self._pinned_ips = pinned_ips
        self._is_ip_literal = is_ip_literal

    def _matches_expected_host(self, host: str) -> bool:
        candidate = host.strip("[]").rstrip(".").lower()
        if self._is_ip_literal:
            try:
                return ipaddress.ip_address(candidate) == ipaddress.ip_address(self._expected_host)
            except ValueError:
                return False
        return candidate == self._expected_host

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: Optional[float] = None,
        local_address: Optional[str] = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        if port != self._expected_port or not self._matches_expected_host(host):
            raise httpcore.ConnectError(
                f"Blocked unexpected media destination {host!r}:{port}"
            )

        last_err: Optional[Exception] = None
        for ip_str in self._pinned_ips:
            if not is_safe_ip(ipaddress.ip_address(ip_str)):
                raise httpcore.ConnectError(f"Blocked unsafe media IP: {ip_str}")
            try:
                # Pass the validated IP literal directly so connect_tcp performs no DNS lookup.
                stream = super().connect_tcp(
                    ip_str,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_err = exc
                continue

            sock = stream.get_extra_info("socket")
            if sock is not None:
                try:
                    peer_ip_raw = str(sock.getpeername()[0]).split("%")[0]
                    peer_safe = is_safe_ip(ipaddress.ip_address(peer_ip_raw))
                except Exception:
                    peer_safe = False
                if not peer_safe:
                    stream.close()
                    raise httpcore.ConnectError("Blocked unsafe media socket peer")
            return stream

        if last_err is not None:
            raise last_err
        raise httpcore.ConnectError("No validated public IP addresses available")


class _CoreResponseStream(httpx.SyncByteStream):
    def __init__(self, response: httpcore.Response) -> None:
        self._response = response

    def __iter__(self) -> Iterator[bytes]:
        yield from self._response.iter_stream()

    def close(self) -> None:
        self._response.close()


class _PinnedMediaTransport(httpx.BaseTransport):
    """Single-hop httpx transport backed by ``_PinnedSafeBackend``.

    Preserves the original URL host for both the ``Host`` header and TLS SNI /
    certificate hostname verification while pinning the TCP connection to the
    already-validated public IP address(es).
    """

    def __init__(self, target: _ValidatedMediaTarget) -> None:
        backend = _PinnedSafeBackend(
            expected_host=target.hostname,
            expected_port=target.port,
            pinned_ips=target.ips,
            is_ip_literal=target.is_ip_literal,
        )
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            max_connections=1,
            max_keepalive_connections=0,
            network_backend=backend,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        assert isinstance(request.stream, httpx.SyncByteStream)
        req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        try:
            resp = self._pool.handle_request(req)
        except httpcore.TimeoutException as exc:
            raise httpx.TimeoutException(str(exc)) from exc
        except httpcore.NetworkError as exc:
            raise httpx.ConnectError(str(exc)) from exc
        except httpcore.ProtocolError as exc:
            raise httpx.ProtocolError(str(exc)) from exc
        except httpcore.ProxyError as exc:
            raise httpx.ProxyError(str(exc)) from exc

        return httpx.Response(
            status_code=resp.status,
            headers=resp.headers,
            stream=_CoreResponseStream(resp),
            extensions=resp.extensions,
        )

    def close(self) -> None:
        self._pool.close()


def _is_safe_svg_bytes(data: bytes) -> bool:
    """Reject SVG documents that contain DTD/entity declarations or external URI references."""
    if not data or _SVG_FORBIDDEN_PROLOG_RE.search(data):
        return False
    try:
        root = ET.fromstring(data)
    except Exception:
        return False

    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower() if isinstance(elem.tag, str) else ""
        if tag in _SVG_BLOCKED_TAGS:
            return False
        for attr_name, attr_val in elem.attrib.items():
            local_attr = attr_name.rsplit("}", 1)[-1].lower()
            val = attr_val.strip()
            if local_attr in ("href", "src") and val and not val.startswith("#"):
                return False
            for match in _SVG_CSS_URL_RE.finditer(val):
                ref = match.group(1).strip()
                if ref and not ref.startswith("#"):
                    return False
        if elem.text:
            for match in _SVG_CSS_URL_RE.finditer(elem.text):
                ref = match.group(1).strip()
                if ref and not ref.startswith("#"):
                    return False
    return True


def _get_bounded(
    client: httpx.Client, url: str, headers: dict[str, str], timeout: float
) -> Optional[httpx.Response]:
    """GET a media URL without reading more than ``_MAX_MEDIA_BYTES`` of its body.

    Compressed bodies are refused because one small network chunk can inflate to
    many megabytes, and redirect or error bodies are not read at all.
    """
    deadline = time.monotonic() + max(timeout, _MAX_MEDIA_SECONDS)
    headers = {**headers, "Accept-Encoding": "identity"}
    with client.stream("GET", url, headers=headers) as resp:
        kept = {k: resp.headers[k] for k in ("Location", "Content-Type") if k in resp.headers}
        if resp.status_code != 200:
            return httpx.Response(resp.status_code, headers=kept)
        if resp.headers.get("Content-Encoding", "identity").strip().lower() != "identity":
            return None
        body = bytearray()
        for chunk in resp.iter_raw():
            body += chunk
            if len(body) > _MAX_MEDIA_BYTES or time.monotonic() > deadline:
                return None
        return httpx.Response(200, headers=kept, content=bytes(body))


def _fetch_validated_hop(
    target: _ValidatedMediaTarget,
    headers: dict[str, str],
    timeout: float,
    proxy: Optional[str],
    allow_proxy_dns: bool = False,
) -> Optional[httpx.Response]:
    """Fetch a single validated media hop without DNS rebinding or proxy DNS mismatch.

    Default proxy policy (fail-closed): when a proxy is configured, the client cannot
    inspect or pin the remote proxy's outbound socket peer for hostnames without
    either trusting proxy-side DNS (SSRF via split-horizon/rebinding) or leaking
    local DNS past ``socks5h://`` proxies. Therefore proxied media fetches are
    permitted only for already-validated public IP literals; hostname media URLs
    are skipped when a proxy is active, unless the user opted in to proxy-side DNS
    with ``--pdf-media proxy`` (``allow_proxy_dns``). Ambient environment proxies
    are disabled via ``trust_env=False``.
    """
    if proxy is not None:
        if not target.is_ip_literal and not allow_proxy_dns:
            return None
        with httpx.Client(
            proxy=proxy,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            return _get_bounded(client, target.url, headers, timeout)

    transport = _PinnedMediaTransport(target)
    # Pass proxy=None explicitly so email_orchestrator's httpx.Client patch never injects one.
    with httpx.Client(
        transport=transport,
        proxy=None,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        return _get_bounded(client, target.url, headers, timeout)


def _fetch_and_resize_image(
    url: str,
    max_size: tuple = (600, 600),
    timeout: float = 5.0,
    proxy_media: str = "skip",
) -> Tuple[Optional[Any], bool]:
    if not PIL_AVAILABLE:
        return None, False
    global_timeout = get_global_timeout()
    effective_timeout = global_timeout if global_timeout is not None else timeout
    proxy = None if proxy_media == "direct" else get_proxy()
    via_proxy = proxy is not None and proxy_media == "proxy"
    max_redirects = 5
    current_url = url

    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
        }
        resp = None

        for _ in range(max_redirects + 1):
            target, proxy_skipped = _resolve_media_target(
                current_url, allow_dns=(proxy is None), remote_dns=via_proxy
            )
            if target is None:
                return None, proxy_skipped

            resp = _fetch_validated_hop(
                target,
                headers=headers,
                timeout=effective_timeout,
                proxy=proxy,
                allow_proxy_dns=via_proxy,
            )
            if resp is None:
                return None, (proxy is not None and not via_proxy and not target.is_ip_literal)

            if resp.is_redirect:
                location = resp.headers.get("Location")
                if not location:
                    return None, False
                current_url = urllib.parse.urljoin(current_url, location)
                continue
            break

        if resp is None or resp.is_redirect or resp.status_code != 200:
            return None, False

        content_type = resp.headers.get("Content-Type", "")
        if SVGLIB_AVAILABLE and ("svg" in content_type.lower() or current_url.lower().endswith(".svg")):
            if not _is_safe_svg_bytes(resp.content):
                return None, False
            try:
                drawing = svg2rlg(io.BytesIO(resp.content), resolve_entities=False)
                if drawing and hasattr(drawing, "width") and hasattr(drawing, "height") and drawing.width > 0 and drawing.height > 0:
                    s = min(max_size[0] / drawing.width, max_size[1] / drawing.height)
                    if s < 1.0:
                        drawing.scale(s, s)
                        drawing.width = drawing.width * s
                        drawing.height = drawing.height * s
                    return drawing, False
            except Exception:
                pass

        img_raw = PILImage.open(io.BytesIO(resp.content), formats=_MEDIA_IMAGE_FORMATS)
        # The size comes from the header, so this runs before any pixel is decoded.
        if img_raw.width * img_raw.height > _MAX_MEDIA_PIXELS:
            return None, False
        img = img_raw.convert("RGB")

        # Crop to 1:1 square
        min_dim = min(img.width, img.height)
        left = (img.width - min_dim) / 2
        top = (img.height - min_dim) / 2
        right = (img.width + min_dim) / 2
        bottom = (img.height + min_dim) / 2
        cropped = img.crop((left, top, right, bottom))

        # Scale down only if larger than max_size limit (600x600)
        if cropped.width > max_size[0] or cropped.height > max_size[1]:
            final_img = cropped.resize(max_size, PILImage.Resampling.LANCZOS)
        else:
            final_img = cropped

        img_byte_arr = io.BytesIO()
        final_img.save(img_byte_arr, format="JPEG", quality=90)
        img_byte_arr.seek(0)
        return img_byte_arr, False
    except Exception:
        pass
    return None, False


def fetch_and_resize_image(url: str, max_size: tuple = (600, 600), timeout: float = 5.0) -> Optional[Any]:
    image, _ = _fetch_and_resize_image(url, max_size=max_size, timeout=timeout)
    return image


def download_images_parallel(items: List[tuple], proxy_media: str = "skip") -> dict:
    downloaded_images: dict = {}
    if not items:
        return downloaded_images

    if proxy_media == "direct" and get_proxy_count():
        print(
            "[!] Downloading profile images without the proxy (--pdf-media direct): "
            "image hosts will see your real IP address.",
            file=sys.stderr,
        )

    max_workers = min(10, max(1, len(items)))
    proxy_skipped_count = 0

    def _execute_downloads(progress_callback=None):
        nonlocal proxy_skipped_count
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_url = {
                executor.submit(_fetch_and_resize_image, url, proxy_media=proxy_media): url
                for url, _ in items
            }
            for future in concurrent.futures.as_completed(future_to_url):
                url = future_to_url[future]
                try:
                    image, proxy_skipped = future.result()
                    downloaded_images[url] = image
                    if proxy_skipped:
                        proxy_skipped_count += 1
                except Exception:
                    downloaded_images[url] = None
                if progress_callback:
                    progress_callback()

    if RICH_AVAILABLE:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            transient=True,
        ) as progress:
            task_id = progress.add_task("[cyan]Downloading profile media...", total=len(items))
            _execute_downloads(progress_callback=lambda: progress.advance(task_id))
    else:
        _execute_downloads()

    if proxy_skipped_count:
        noun = "image" if proxy_skipped_count == 1 else "images"
        print(
            f"[!] Skipped {proxy_skipped_count} profile {noun} because a proxy (-P) is active; "
            "hostname media URLs are disabled to prevent proxy-side SSRF. "
            "Use --pdf-media proxy or --pdf-media direct to download them.",
            file=sys.stderr,
        )

    return downloaded_images


def generate_pdf_report(
    target: str,
    scan_type: str,
    results: List[Any],
    total_modules: Optional[int] = None,
    include_media: bool = True,
    version: Optional[str] = None,
    proxy_media: str = "skip",
) -> bytes:
    if proxy_media not in _PDF_MEDIA_MODES:
        raise ValueError(f"proxy_media must be one of {', '.join(_PDF_MEDIA_MODES)}, got {proxy_media!r}")
    if not REPORTLAB_AVAILABLE:
        raise ImportError(
            "ReportLab is required for PDF generation. "
            "Please install it using: pip install user-scanner[pdf] or pip install reportlab pillow svglib"
        )

    # Convert Result objects to dicts if needed
    raw_results = []
    for r in results:
        if hasattr(r, "to_dict"):
            raw_results.append(r.to_dict())
        elif isinstance(r, dict):
            raw_results.append(r)

    if total_modules is None:
        total_modules = len(raw_results)

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=30,
        leftMargin=30,
        topMargin=30,
        bottomMargin=30,
    )

    styles = getSampleStyleSheet()

    header_brand_style = ParagraphStyle(
        "HeaderBrand",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#555555"),
        fontName="Helvetica-Bold",
    )
    header_title_style = ParagraphStyle(
        "HeaderTitle",
        parent=styles["Normal"],
        fontSize=18,
        leading=22,
        textColor=colors.black,
        fontName="Helvetica-Bold",
    )
    header_subtitle_style = ParagraphStyle(
        "HeaderSubtitle",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=colors.HexColor("#555555"),
        fontName="Helvetica",
    )
    date_right_style = ParagraphStyle(
        "DateRight",
        parent=styles["Normal"],
        fontSize=7,
        leading=9,
        textColor=colors.HexColor("#666666"),
        alignment=2,  # Right align
    )
    section_title_style = ParagraphStyle(
        "SectionTitle",
        parent=styles["Heading2"],
        fontSize=12,
        leading=15,
        textColor=colors.black,
        spaceBefore=15,
        spaceAfter=10,
        fontName="Helvetica-Bold",
    )
    normal_style = styles["Normal"]

    elements = []
    date_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    version_str = f" v{version}" if version else ""

    header_left = [
        Paragraph(f"User Scanner{version_str.lower()}", header_brand_style),
        Spacer(1, 2),
        Paragraph("INTELLIGENCE DOSSIER", header_title_style),
        Spacer(1, 2),
        Paragraph("AUTOMATED OSINT EXTRACTION", header_subtitle_style),
    ]

    header_right = [
        Paragraph(
            "<font size=9 color='#dc2626' name='Helvetica-Bold'>CONFIDENTIAL / INTERNAL</font><br/>"
            + date_str,
            date_right_style,
        )
    ]

    # Header Table
    header_data = [[header_left, header_right]]
    header_table = Table(header_data, colWidths=[4.2 * inch, 2.8 * inch])
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                ("LINEBELOW", (0, 0), (-1, -1), 1, colors.HexColor("#222222")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    elements.append(header_table)
    elements.append(Spacer(1, 20))

    hits = [
        r
        for r in raw_results
        if str(r.get("status", "")).lower() in ["found", "registered", "taken"]
    ]

    # Summary Box
    summary_data = [
        [
            Paragraph(
                f"<font size=7 color='#6b7280'>SUBJECT TARGET</font><br/><font size=10 name='Helvetica-Bold'>{html.escape(str(target))}</font>",
                normal_style,
            ),
            Paragraph(
                f"<font size=7 color='#6b7280'>SCAN PARAMETER</font><br/><font size=10 name='Helvetica-Bold'>{html.escape(scan_type.upper())}</font>",
                normal_style,
            ),
            Paragraph(
                f"<font size=7 color='#6b7280'>DATE OF REPORT</font><br/><font size=10 name='Helvetica-Bold'>{html.escape(date_str)}</font>",
                normal_style,
            ),
            Paragraph(
                f"<font size=7 color='#6b7280'>TOTAL FINDINGS</font><br/><font size=10 name='Helvetica-Bold'>{len(hits)} Hits across {total_modules} vectors</font>",
                normal_style,
            ),
        ]
    ]
    summary_table = Table(summary_data, colWidths=[1.8 * inch] * 4)
    summary_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fafafa")),
                ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#e5e7eb")),
                ("PADDING", (0, 0), (-1, -1), 10),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )
    elements.append(summary_table)

    # Profile Photos Grid
    if include_media and PIL_AVAILABLE:
        unique_photos = {}
        for idx, hit in enumerate(hits):
            media = hit.get("media", {})
            extra = hit.get("extra", {})
            
            urls: List[str] = []
            
            if isinstance(media, dict) and media:
                urls.extend(str(v) for v in media.values() if v)
            elif isinstance(extra, dict) and extra:
                for k, v in extra.items():
                    if v and isinstance(v, str):
                        k_lower = k.lower()
                        if any(x in k_lower for x in IMAGE_HEURISTIC_KEYS):
                            urls.append(v)
                            
            for url in urls:
                if url and isinstance(url, str) and url.startswith("http") and url not in unique_photos:
                    unique_photos[url] = {
                        "site": hit.get("site_name", "Unknown"),
                        "slNo": idx + 1,
                    }

        if unique_photos:
            items = list(unique_photos.items())
            downloaded_images = download_images_parallel(items, proxy_media=proxy_media)

            photo_cells = []
            for url, info in items:
                img_io_or_drawing = downloaded_images.get(url)
                if img_io_or_drawing:
                    if isinstance(img_io_or_drawing, io.BytesIO):
                        rl_img = RLImage(img_io_or_drawing, width=60, height=60)
                    else:
                        # For SVGs, we must scale the layout drawing itself to 60x60
                        drawing = img_io_or_drawing
                        if hasattr(drawing, "width") and hasattr(drawing, "height") and drawing.width > 0 and drawing.height > 0:
                            s = min(60.0 / drawing.width, 60.0 / drawing.height)
                            drawing.scale(s, s)
                            drawing.width = drawing.width * s
                            drawing.height = drawing.height * s
                        rl_img = drawing
                    caption = Paragraph(
                        f"<font size=6 color='#6b7280'>{info['slNo']}. {html.escape(str(info['site']))}</font>",
                        ParagraphStyle("c", alignment=1),
                    )
                    photo_cells.append([rl_img, caption])

            if photo_cells:
                elements.append(
                    Paragraph("IDENTIFIED PROFILE MEDIA", section_title_style)
                )
                row = []
                grid_data = []
                for cell in photo_cells:
                    cell_table = Table(
                        [[cell[0]], [cell[1]]], colWidths=[65], rowHeights=[65, 15]
                    )
                    cell_table.setStyle(
                        TableStyle(
                            [
                                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                (
                                    "BOX",
                                    (0, 0),
                                    (0, 0),
                                    1,
                                    colors.HexColor("#e5e7eb"),
                                ),
                                (
                                    "BACKGROUND",
                                    (0, 0),
                                    (0, 0),
                                    colors.HexColor("#f3f4f6"),
                                ),
                            ]
                        )
                    )
                    row.append(cell_table)
                    if len(row) == 7:
                        grid_data.append(row)
                        row = []
                if row:
                    while len(row) < 7:
                        row.append("")
                    grid_data.append(row)

                grid_table = Table(grid_data)
                grid_table.setStyle(
                    TableStyle(
                        [
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ]
                    )
                )
                elements.append(grid_table)
                elements.append(Spacer(1, 10))

    # Footprint Table
    elements.append(Paragraph("DIGITAL FOOTPRINT MAPPING", section_title_style))

    is_cross_scan = "cross" in scan_type.lower()

    if is_cross_scan:
        table_data = [
            [
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>SL</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>TARGET</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>PLATFORM</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>CATEGORY</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>STATUS</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>IDENTIFIED URL</font>",
                    normal_style,
                ),
            ]
        ]
    else:
        table_data = [
            [
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>SL</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>PLATFORM</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>CATEGORY</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>STATUS</font>",
                    normal_style,
                ),
                Paragraph(
                    "<font size=8 name='Helvetica-Bold' color='#374151'>IDENTIFIED URL</font>",
                    normal_style,
                ),
            ]
        ]

    for idx, hit in enumerate(hits):
        status = str(hit.get("status", "Unknown"))
        status_color = (
            "#16a34a"
            if status.lower() in ["found", "registered", "taken"]
            else "#111111"
        )
        url_text = truncate(hit.get("url", "N/A"), 100)
        target_val = html.escape(str(hit.get("email") or hit.get("username") or ""))

        if is_cross_scan:
            table_data.append(
                [
                    Paragraph(
                        f"<font size=8>{idx + 1}</font>",
                        ParagraphStyle("C", alignment=1),
                    ),
                    Paragraph(
                        f"<font size=8>{target_val}</font>", normal_style
                    ),
                    Paragraph(
                        f"<font size=8>{html.escape(str(hit.get('site_name', '')))}</font>", normal_style
                    ),
                    Paragraph(
                        f"<font size=8>{html.escape(str(hit.get('category', '')))}</font>", normal_style
                    ),
                    Paragraph(
                        f"<font size=8 color='{status_color}'>{html.escape(status)}</font>",
                        normal_style,
                    ),
                    Paragraph(
                        f"<font size=7 color='#2563eb'>{html.escape(url_text)}</font>", normal_style
                    ),
                ]
            )
        else:
            table_data.append(
                [
                    Paragraph(
                        f"<font size=8>{idx + 1}</font>",
                        ParagraphStyle("C", alignment=1),
                    ),
                    Paragraph(
                        f"<font size=8>{html.escape(str(hit.get('site_name', '')))}</font>", normal_style
                    ),
                    Paragraph(
                        f"<font size=8>{html.escape(str(hit.get('category', '')))}</font>", normal_style
                    ),
                    Paragraph(
                        f"<font size=8 color='{status_color}'>{html.escape(status)}</font>",
                        normal_style,
                    ),
                    Paragraph(
                        f"<font size=7 color='#2563eb'>{html.escape(url_text)}</font>", normal_style
                    ),
                ]
            )

    if is_cross_scan:
        data_table = Table(
            table_data,
            colWidths=[0.4 * inch, 1.5 * inch, 1.2 * inch, 0.9 * inch, 0.9 * inch, 2.4 * inch],
            repeatRows=1,
        )
    else:
        data_table = Table(
            table_data,
            colWidths=[0.5 * inch, 1.5 * inch, 1.2 * inch, 1.0 * inch, 3.1 * inch],
            repeatRows=1,
        )
    data_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
                ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#e5e7eb")),
                ("INNERGRID", (0, 0), (-1, -1), 1, colors.HexColor("#e5e7eb")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
                ("TOPPADDING", (0, 0), (-1, 0), 5),
            ]
        )
    )
    elements.append(data_table)

    # Deep Metadata Cards
    hits_with_meta = []
    for hit in hits:
        meta = clean_metadata(hit.get("extra"))
        media = hit.get("media")
        if media and isinstance(media, dict):
            for k, v in media.items():
                if v:
                    meta.append((k, v))
        if meta:
            hits_with_meta.append((hit, meta))

    if hits_with_meta:
        elements.append(
            Paragraph("EXTRACTED DEEP INTELLIGENCE", section_title_style)
        )

        for hit, meta in hits_with_meta:
            site_title = html.escape(str(hit.get('site_name', '')))
            target_val = html.escape(str(hit.get("email") or hit.get("username") or ""))
            if is_cross_scan and target_val:
                site_title += f" ({target_val})"

            meta_elements = [
                Paragraph(
                    f"<font size=10 name='Helvetica-Bold'>{site_title}</font>",
                    normal_style,
                ),
                Spacer(1, 5),
            ]

            meta_grid = []
            row = []
            for k, v in meta:
                key_para = f"<font size=7 color='#6b7280'>{html.escape(str(k).replace('_', ' ').upper())}</font>"
                val_para = (
                    f"<font size=8 color='#1f2937'>{html.escape(truncate(v, 200))}</font>"
                )
                cell = Paragraph(f"{key_para}<br/>{val_para}", normal_style)
                row.append(cell)
                if len(row) == 2:
                    meta_grid.append(row)
                    row = []
            if row:
                row.append("")
                meta_grid.append(row)

            if meta_grid:
                m_table = Table(meta_grid, colWidths=[3.6 * inch, 3.6 * inch])
                m_table.setStyle(
                    TableStyle(
                        [
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                            ("TOPPADDING", (0, 0), (-1, -1), 0),
                        ]
                    )
                )
                meta_elements.append(m_table)

            block_table = Table([[meta_elements]], colWidths=[7.2 * inch])
            block_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f9fafb")),
                        ("BOX", (0, 0), (-1, -1), 1, colors.HexColor("#f3f4f6")),
                        ("PADDING", (0, 0), (-1, -1), 8),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 12),
                    ]
                )
            )

            elements.append(KeepTogether(block_table))
            elements.append(Spacer(1, 10))

    doc.build(elements)
    buffer.seek(0)
    return buffer.read()
