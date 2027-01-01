import json
import re
import threading
import time

import httpx
from colorama import Fore, Style

from user_scanner.core.helpers import _get_config_path, get_global_timeout, load_config
from user_scanner.core.terminal import strip_terminal_controls
from user_scanner.core.version import load_local_version

LEAKCHECK_API_URL = "https://leakcheck.io/api/public"
LEAKCHECK_ATTRIBUTION_URL = "https://leakcheck.io/?from=gh_userscanner_cli"
MIN_REQUEST_INTERVAL = 1.0
MAX_DISPLAY_SOURCES = 25

_HEX_HASH_RE = re.compile(r"^[0-9a-fA-F]{24,64}$")
_PHONE_DIGITS_RE = re.compile(r"^[0-9]{6,}$")

_rate_lock = threading.Lock()
_last_request_at: float | None = None

# Color configs
R = Fore.RED
G = Fore.GREEN
C = Fore.CYAN
Y = Fore.YELLOW
M = Fore.MAGENTA
X = Style.RESET_ALL


def update_leakcheck_preference(show_prompt: bool) -> None:
    """Update the saved LeakCheck prompt preference in config.json."""
    cp = _get_config_path()
    content = load_config()
    content["auto_leakcheck_prompt"] = show_prompt
    cp.write_text(json.dumps(content, indent=2))


def check_leakcheck_permission(target: str) -> bool:
    """Display privacy notice and prompt before querying LeakCheck."""
    config = load_config()
    if not config.get("auto_leakcheck_prompt", True):
        return True

    safe_target = strip_terminal_controls(target)
    print(f"\n{Y}[!] PRIVACY NOTICE & DISCLAIMER:{X}")
    print("    LeakCheck is a third-party data breach lookup service.")
    print(
        f"    By proceeding, the identifier '{C}{safe_target}{Y}' will be sent to their public API."
    )
    print(f"    LeakCheck states that it does not store queries: https://leakcheck.io/privacy{X}")

    while True:
        try:
            choice = (
                input(f"\n{C}Query LeakCheck? (y/n/d for don't ask again): {X}")
                .lower()
                .strip()
            )
        except (EOFError, KeyboardInterrupt):
            print(f"{Y}[i] LeakCheck scan skipped.{X}")
            return False

        if choice == "y":
            return True
        if choice == "n":
            print(f"{Y}[i] LeakCheck scan skipped.{X}")
            return False
        if choice == "d":
            update_leakcheck_preference(False)
            print(f"{G}[+] Preference saved. You won't be prompted again.{X}")
            return True
        print(f"{R}[!] Please enter 'y', 'n', or 'd'.{X}")


def _unsupported_username_reason(target: str) -> str | None:
    """Return a skip reason if LeakCheck's auto-detector treats the username as another type."""
    if _HEX_HASH_RE.fullmatch(target):
        return "24-64 hex characters are treated as an email hash, not a username"
    if _PHONE_DIGITS_RE.fullmatch(target):
        return "6 or more digits are treated as a phone number, not a username"
    return None


def _wait_for_rate_limit() -> None:
    """Respect LeakCheck public API's 1 request/second rate limit."""
    global _last_request_at
    with _rate_lock:
        if _last_request_at is not None:
            elapsed = time.monotonic() - _last_request_at
            if elapsed < MIN_REQUEST_INTERVAL:
                time.sleep(MIN_REQUEST_INTERVAL - elapsed)
        _last_request_at = time.monotonic()


def run_leakcheck_scan(target: str, is_email: bool = False) -> None:
    """Fetch and display data breach intelligence from LeakCheck's public API."""
    target_type = "email" if is_email else "username"
    safe_target = strip_terminal_controls(target)

    if not is_email:
        skip_reason = _unsupported_username_reason(target)
        if skip_reason:
            print(
                f"{Y}[i] Skipping LeakCheck lookup for '{safe_target}': {skip_reason}.{X}"
            )
            return

    if not check_leakcheck_permission(target):
        return

    print(f"\n{M}== LEAKCHECK DATA BREACH INTELLIGENCE =={X}")
    print(
        f"{C}[i] Attribution: Data provided by LeakCheck ({LEAKCHECK_ATTRIBUTION_URL}){X}"
    )
    print(f"{C}[*] Querying LeakCheck for {safe_target}...{X}")

    version, _ = load_local_version()
    headers = {"User-Agent": f"user-scanner/{version}"}
    timeout = get_global_timeout() or 10.0

    try:
        _wait_for_rate_limit()
        with httpx.Client(timeout=timeout) as client:
            response = client.get(
                LEAKCHECK_API_URL,
                params={"check": target},
                headers=headers,
            )

        if response.status_code == 429:
            print(
                f"{R}[✘] LeakCheck rate limit exceeded (1 req/sec). Please wait and try again.{X}"
            )
            return

        if response.status_code != 200:
            print(f"{R}[✘] LeakCheck API error: HTTP {response.status_code}{X}")
            return

        try:
            data = response.json()
        except ValueError:
            print(f"{R}[✘] LeakCheck API error: Invalid JSON response{X}")
            return

        if not isinstance(data, dict):
            print(f"{R}[✘] LeakCheck API error: Unexpected response format{X}")
            return

        if data.get("success") is not True:
            error_msg = strip_terminal_controls(
                str(data.get("error") or "Unknown error")
            )
            if error_msg.strip().lower() == "not found":
                print(
                    f"{G}[✔] No data found for this {target_type} in LeakCheck database.{X}"
                )
            else:
                print(f"{Y}[!] LeakCheck did not accept query: {error_msg}{X}")
            return

        found = data.get("found", 0)
        fields = [
            strip_terminal_controls(str(field))
            for field in (data.get("fields") or [])
            if field
        ]
        sources = data.get("sources") or []

        if not found and not sources:
            print(
                f"{G}[✔] No data breaches found for this {target_type} in LeakCheck database.{X}"
            )
            return

        print(
            f"{R}[!] FOUND {found} DATA BREACH RECORD(S) ASSOCIATED WITH THIS {target_type.upper()}!{X}"
        )

        if fields:
            print(f"  - Exposed Fields: {', '.join(fields)}")

        if isinstance(sources, list) and sources:
            print("  - Sources:")
            for source in sources[:MAX_DISPLAY_SOURCES]:
                if not isinstance(source, dict):
                    continue
                name = strip_terminal_controls(str(source.get("name") or "Unknown"))
                date = strip_terminal_controls(str(source.get("date") or "")).strip()
                if date:
                    print(f"    • {name} ({date})")
                else:
                    print(f"    • {name}")
            remaining = len(sources) - MAX_DISPLAY_SOURCES
            if remaining > 0:
                print(f"    ... and {remaining} more source(s)")

    except Exception as e:
        print(
            f"{R}[✘] Error connecting to LeakCheck: {strip_terminal_controls(str(e))}{X}"
        )
