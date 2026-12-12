"""Bounds and boundary validation for scan inputs, shared by the CLI and the MCP server.

Every public entry point validates these values itself instead of relying on
what a downstream library happens to do with them: ``islice`` raises on a
negative stop, ``time.sleep`` on a negative delay, a falsy timeout is silently
replaced by the default (``get_global_timeout() or 15.0``), and unvalidated
targets or proxy lists waste third-party traffic or exhaust memory.

Each check returns the normalized value or raises ``ValueError`` with a
message that names the option, so the CLI can turn it into an error message
and the MCP server can return it to the client unchanged.
"""

import math
import re
import sys
import unicodedata
from typing import Any, Optional
from urllib.parse import urlsplit

# Pragmatic RFC 5322 / email-validator-style syntax check: an unquoted
# dot-atom local part, a dotted host name, and an alphabetic TLD. It does not
# accept quoted local parts, IP-address literals, or internationalized (IDN)
# domains — none of which the scanners target.
_EMAIL_LOCAL = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
_EMAIL_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL_RE = re.compile(rf"{_EMAIL_LOCAL}@(?:{_EMAIL_LABEL}\.)+[A-Za-z]{{2,63}}")

# RFC 5321 maximum length for an email address.
MAX_EMAIL_LENGTH = 254

# Maximum length for a single username target. Platform handles are much
# shorter; bounding at 255 keeps unusual inputs and patterns working while
# rejecting huge strings before they hit logs, formatters, or validators.
MAX_USERNAME_LENGTH = 255

# Maximum length for a category or module scope identifier.
MAX_SCOPE_LENGTH = 128

# Maximum number of proxy URLs accepted for a single scan (CLI file or MCP).
MAX_PROXIES = 1000

# Maximum length for a single proxy URL entry.
MAX_PROXY_LENGTH = 2048

# Proxy URL schemes supported by httpx / curl_cffi transports.
ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks4a", "socks5", "socks5h"})

# Longest timeout or delay accepted, in seconds. A larger value is far more
# likely a typo (milliseconds, an extra zero) than an intended hour-long wait.
MAX_SECONDS = 3600.0

# Most requests allowed in flight at once. The username orchestrator builds a
# thread pool of twice this size, so an unbounded value lets one MCP call or
# CLI typo exhaust threads or memory before any scan starts (#717). The
# defaults are 60 (username) and 25 (email).
MAX_CONCURRENCY = 500

# Rounds of link-following. Each round pivots off every account the previous
# one found, so an unbounded depth is a scan that does not finish.
MAX_CROSS_DEPTH = 5

# Full-module sweeps one cross-scan may spend. The default is 3, and each
# sweep walks every module of that target's kind.
MAX_CROSS_SWEEP = 20

# Validator calls one cross-scan may start, shared by rounds, sweeps, named
# sites, and email pivots. A username sweep is hundreds of calls, so this
# still covers the default sweep of 3 and stops a pivot graph from
# multiplying past it.
MAX_CROSS_CALLS = 4000

_DISALLOWED_UNICODE_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def _has_control_chars(text: str) -> bool:
    """Return True if ``text`` contains C0/C1 controls, bidi/format chars, or line separators."""
    return any(unicodedata.category(ch) in _DISALLOWED_UNICODE_CATEGORIES for ch in text)


def is_valid_email(email: str) -> bool:
    if not isinstance(email, str) or not email or len(email) > MAX_EMAIL_LENGTH:
        return False
    local, _, domain = email.rpartition("@")
    if len(local) > 64 or len(domain) > 253:
        return False
    return bool(EMAIL_RE.fullmatch(email))


def check_username(value: Any) -> str:
    """Validate a username target for type, emptiness, length, and control characters."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid username value: expected string, got {type(value).__name__}")
    if not value or not value.strip():
        raise ValueError("Username must not be empty")
    if len(value) > MAX_USERNAME_LENGTH:
        raise ValueError(
            f"Username must be at most {MAX_USERNAME_LENGTH} characters, got {len(value)}"
        )
    if _has_control_chars(value):
        raise ValueError("Username must not contain control characters")
    return value


def check_email(value: Any) -> str:
    """Validate an email target for type, length, control characters, and RFC syntax."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid email value: expected string, got {type(value).__name__}")
    if not value or not value.strip():
        raise ValueError("Email must not be empty")
    if len(value) > MAX_EMAIL_LENGTH:
        raise ValueError(
            f"Email must be at most {MAX_EMAIL_LENGTH} characters, got {len(value)}"
        )
    if _has_control_chars(value):
        raise ValueError("Email must not contain control characters")
    if not is_valid_email(value):
        raise ValueError("Invalid email format")
    return value


def check_bool(name: str, value: Any) -> bool:
    """Return ``value`` only if it is strictly a ``bool`` (reject truthy strings/ints)."""
    if not isinstance(value, bool):
        raise ValueError(f"Invalid {name} value: expected boolean, got {type(value).__name__}")
    return value


def check_choice(name: str, value: Any, choices: tuple[str, ...]) -> str:
    """Return ``value`` if it is a string present in ``choices``."""
    if not isinstance(value, str) or value not in choices:
        allowed = ", ".join(repr(c) for c in choices)
        raise ValueError(f"Invalid {name} value: {value!r}. Expected one of: {allowed}")
    return value


def check_scope_name(name: str, value: Any) -> Optional[str]:
    """Validate an optional ``category`` or ``module`` string."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"Invalid {name} value: expected string, got {type(value).__name__}")
    if value == "":
        return None
    if len(value) > MAX_SCOPE_LENGTH:
        raise ValueError(
            f"{name.capitalize()} must be at most {MAX_SCOPE_LENGTH} characters, got {len(value)}"
        )
    if _has_control_chars(value):
        raise ValueError(f"{name.capitalize()} must not contain control characters")
    return value


def check_proxy_url(value: Any) -> str:
    """Validate and normalize a single proxy URL entry."""
    if not isinstance(value, str):
        raise ValueError(f"Invalid proxy URL: expected string, got {type(value).__name__}")
    if _has_control_chars(value):
        raise ValueError("Proxy URL must not contain control characters")
    entry = value.strip()
    if not entry:
        raise ValueError("Proxy URL must not be empty")
    if len(entry) > MAX_PROXY_LENGTH:
        raise ValueError(
            f"Proxy URL must be at most {MAX_PROXY_LENGTH} characters, got {len(entry)}"
        )
    if any(ch.isspace() for ch in entry):
        raise ValueError(f"Invalid proxy URL: {entry!r}")

    normalized = entry if "://" in entry else "http://" + entry
    try:
        parsed = urlsplit(normalized)
        _ = parsed.port
    except ValueError as e:
        raise ValueError(f"Invalid proxy URL: {entry!r}") from e

    if parsed.scheme.lower() not in ALLOWED_PROXY_SCHEMES or not parsed.hostname:
        raise ValueError(f"Invalid proxy URL: {entry!r}")
    return normalized


def check_proxies(value: Any) -> list[str]:
    """Validate a list of proxy URLs with strict type, length, and count bounds."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(
            f"Invalid proxies value: expected list of strings, got {type(value).__name__}"
        )
    if len(value) > MAX_PROXIES:
        raise ValueError(
            f"Proxies list must contain at most {MAX_PROXIES} entries, got {len(value)}"
        )
    if not value:
        return []

    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(
                f"Invalid proxy entry: expected string, got {type(item).__name__}"
            )
        if _has_control_chars(item):
            raise ValueError("Proxy URL must not contain control characters")
        stripped = item.strip()
        if not stripped or stripped.startswith("#"):
            continue
        normalized.append(check_proxy_url(stripped))

    if not normalized:
        raise ValueError("No valid proxies found in list")
    return normalized


def check_int(name: str, value: Any, minimum: int, maximum: Optional[int] = None) -> int:
    """Return ``value`` as an int in ``[minimum, maximum]``.

    Accepts ints and integral numeric strings. Booleans and non-integral
    floats are rejected rather than truncated, so ``2.7`` never becomes 2.
    """
    if isinstance(value, bool):
        raise ValueError(f"Invalid {name} value: {value!r}")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"Invalid {name} value: {value!r}")
        value = int(value)
    try:
        number = int(value)
    except (TypeError, ValueError) as e:
        raise ValueError(f"Invalid {name} value: {value!r}") from e
    if number < minimum:
        raise ValueError(f"{name.capitalize()} must be at least {minimum}, got {number}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{name.capitalize()} must be at most {maximum}, got {number}")
    return number


def check_seconds(name: str, value: Any, *, allow_zero: bool) -> float:
    """Return ``value`` as a finite number of seconds, at most ``MAX_SECONDS``.

    ``allow_zero`` separates a delay, where 0 means "no delay", from a
    timeout, where 0 would mean "fail every request immediately".
    """
    if isinstance(value, bool):
        raise ValueError(f"Invalid {name} value: {value!r}")
    try:
        seconds = float(value)
    except (TypeError, ValueError) as e:
        raise ValueError(f"Invalid {name} value: {value!r}") from e
    if not math.isfinite(seconds):
        raise ValueError(f"{name.capitalize()} must be a finite number of seconds, got {value!r}")
    if seconds < 0 or (seconds == 0 and not allow_zero):
        bound = "at least 0" if allow_zero else "greater than 0"
        raise ValueError(f"{name.capitalize()} must be {bound} seconds, got {value!r}")
    if seconds > MAX_SECONDS:
        raise ValueError(f"{name.capitalize()} must be at most {MAX_SECONDS:g} seconds, got {value!r}")
    return seconds


def check_stop(value: Any) -> int:
    """Permutation limit: at least one target must be scanned."""
    return check_int("stop", value, 1, sys.maxsize)


def check_delay(value: Any) -> float:
    return check_seconds("delay", value, allow_zero=True)


def check_timeout(value: Any) -> float:
    return check_seconds("timeout", value, allow_zero=False)


def check_concurrency(value: Any) -> int:
    return check_int("concurrency", value, 1, MAX_CONCURRENCY)


def check_cross_depth(value: Any) -> int:
    """Rounds of link-following; ``run_cross_scan`` always runs at least one."""
    return check_int("cross depth", value, 1, MAX_CROSS_DEPTH)


def check_cross_sweep(value: Any) -> int:
    """Targets swept against every module; 0 disables sweeping."""
    return check_int("cross sweep", value, 0, MAX_CROSS_SWEEP)
