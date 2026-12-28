import json

import httpx
from colorama import Fore, Style

from user_scanner.core.helpers import _get_config_path, get_global_timeout, load_config
from user_scanner.core.terminal import strip_terminal_controls
from user_scanner.core.version import load_local_version

VANTAPRISM_API_URL = "https://api.vantaprism.io/v1/osint"
VANTAPRISM_ATTRIBUTION_URL = "https://vantaprism.io"
MAX_DISPLAY_MACHINES = 10

# Color configs
R = Fore.RED
G = Fore.GREEN
C = Fore.CYAN
Y = Fore.YELLOW
M = Fore.MAGENTA
X = Style.RESET_ALL


def update_vantaprism_preference(show_prompt: bool) -> None:
    """Update the saved VantaPrism prompt preference in config.json."""
    cp = _get_config_path()
    content = load_config()
    content["auto_vantaprism_prompt"] = show_prompt
    cp.write_text(json.dumps(content, indent=2))


def check_vantaprism_permission(target: str) -> bool:
    """Display privacy notice and prompt before querying VantaPrism."""
    config = load_config()
    if not config.get("auto_vantaprism_prompt", True):
        return True

    safe_target = strip_terminal_controls(target)
    print(f"\n{Y}[!] PRIVACY NOTICE & DISCLAIMER:{X}")
    print("    VantaPrism is a third-party infostealer lookup service.")
    print(
        f"    By proceeding, the identifier '{C}{safe_target}{Y}' will be sent to their free API."
    )
    print(f"    They may log queries. We are not responsible for their data handling.{X}")

    while True:
        try:
            choice = (
                input(f"\n{C}Query VantaPrism? (y/n/d for don't ask again): {X}")
                .lower()
                .strip()
            )
        except (EOFError, KeyboardInterrupt):
            print(f"{Y}[i] VantaPrism scan skipped.{X}")
            return False

        if choice == "y":
            return True
        if choice == "n":
            print(f"{Y}[i] VantaPrism scan skipped.{X}")
            return False
        if choice == "d":
            update_vantaprism_preference(False)
            print(f"{G}[+] Preference saved. You won't be prompted again.{X}")
            return True
        print(f"{R}[!] Please enter 'y', 'n', or 'd'.{X}")


def _clean(value: object) -> str:
    return strip_terminal_controls(str(value)).strip()


def _print_machine(index: int, machine: dict) -> None:
    """Print one infected computer, leaving out the fields the API did not send."""
    antiviruses = machine.get("antiviruses") or []
    top_logins = machine.get("top_logins") or []
    rows = (
        ("Stealer Family", machine.get("stealer_family")),
        ("Date Compromised", machine.get("date_compromised")),
        ("Operating System", machine.get("os")),
        ("Country", machine.get("country")),
        ("Antiviruses", ", ".join(str(a) for a in antiviruses)),
        ("Saved Logins", machine.get("credentials")),
        ("Sample Logins Found", ", ".join(str(login) for login in top_logins[:3])),
    )
    print(f"\n  {Y}Infection #{index}:{X}")
    for label, value in rows:
        if value not in (None, ""):
            print(f"    - {label}: {_clean(value)}")


def run_vantaprism_scan(target: str, is_email: bool = False) -> None:
    """Fetch and display infostealer infections from VantaPrism's free API."""
    if not check_vantaprism_permission(target):
        return

    target_type = "email" if is_email else "username"
    safe_target = strip_terminal_controls(target)

    print(f"\n{M}== VANTAPRISM INFOSTEALER INTELLIGENCE =={X}")
    print(
        f"{C}[i] Attribution: Data from VantaPrism ({VANTAPRISM_ATTRIBUTION_URL}){X}"
    )
    print(f"{C}[*] Querying VantaPrism for {safe_target}...{X}")

    version, _ = load_local_version()

    try:
        with httpx.Client(timeout=get_global_timeout() or 10.0) as client:
            response = client.get(
                f"{VANTAPRISM_API_URL}/{target_type}",
                params={"value": target},
                headers={"User-Agent": f"user-scanner/{version}"},
            )

        if response.status_code == 429:
            wait = _clean(response.headers.get("Retry-After") or "")
            hint = f"Try again in {wait}s." if wait else "Please wait and try again."
            print(f"{R}[✘] VantaPrism rate limit exceeded. {hint}{X}")
            return

        if response.status_code == 400:
            print(f"{Y}[!] VantaPrism did not accept this {target_type}.{X}")
            return

        if response.status_code != 200:
            print(f"{R}[✘] VantaPrism API error: HTTP {response.status_code}{X}")
            return

        try:
            body = response.json()
            machines = body["data"]["machines"]
        except (ValueError, KeyError, TypeError):
            machines = None
        if not isinstance(machines, list):
            print(f"{R}[✘] VantaPrism API error: Unexpected response format{X}")
            return

        if not machines:
            print(
                f"{G}[✔] No infostealer infections found for this {target_type} in VantaPrism.{X}"
            )
            return

        # The API pages its results, so a cursor means there are more than these.
        has_more = bool(body.get("nextCursor"))
        total = f"{len(machines)}{'+' if has_more else ''}"
        print(
            f"{R}[!] FOUND {total} INFOSTEALER INFECTION(S) ASSOCIATED WITH THIS {target_type.upper()}!{X}"
        )
        for index, machine in enumerate(machines[:MAX_DISPLAY_MACHINES], 1):
            _print_machine(index, machine)
        if has_more or len(machines) > MAX_DISPLAY_MACHINES:
            print(f"\n  ... showing the first {min(len(machines), MAX_DISPLAY_MACHINES)}")

        print(
            f"\n{Y}[!] Security Notice:{X} All credentials saved on infected computers are at risk."
        )

    except Exception as e:
        print(
            f"{R}[✘] Error connecting to VantaPrism: {strip_terminal_controls(str(e))}{X}"
        )
