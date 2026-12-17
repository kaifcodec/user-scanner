import httpx
import json
from colorama import Fore, Style
from user_scanner.core.helpers import load_config, _get_config_path

# Color configs
R = Fore.RED
G = Fore.GREEN
C = Fore.CYAN
Y = Fore.YELLOW
M = Fore.MAGENTA
X = Style.RESET_ALL

API_URL = "https://api.darkradar.com/api/data"


def update_darkradar_preference(show_prompt: bool):
    """Updates the config file using the existing helper logic."""
    cp = _get_config_path()
    content = load_config()
    content["auto_darkradar_prompt"] = show_prompt
    cp.write_text(json.dumps(content, indent=2))


def check_darkradar_permission(target: str) -> bool:
    """Disclaimers and prompts based on user config."""
    config = load_config()

    if not config.get("auto_darkradar_prompt", True):
        return True

    print(f"\n{Y}[!] PRIVACY NOTICE & DISCLAIMER:{X}")
    print("    Dark Radar is a third-party intelligence service.")
    print(f"    By proceeding, the identifier '{C}{target}{Y}' will be sent to their API.")
    print(f"    They may log queries. We are not responsible for their data handling.{X}")

    while True:
        choice = input(f"\n{C}Query Dark Radar? (y/n/d for don't ask again): {X}").lower().strip()
        if choice == 'y':
            return True
        elif choice == 'n':
            print(f"{Y}[i] Dark Radar scan skipped.{X}")
            return False
        elif choice == 'd':
            update_darkradar_preference(False)
            print(f"{G}[+] Preference saved. You won't be prompted again.{X}")
            return True
        else:
            print(f"{R}[!] Please enter 'y', 'n', or 'd'.{X}")


def run_darkradar_scan(target: str, is_email: bool = False):
    """
    Fetch and display a masked infostealer summary from Dark Radar's free API.
    No API key is needed; results are summaries (no device or credential details).
    Docs: https://darkradar.com/docs/free-api
    """
    if not check_darkradar_permission(target):
        return

    search_type = "email" if is_email else "username"

    print(f"\n{M}== DARK RADAR INFOSTEALER INTELLIGENCE =={X}")
    print(f"{C}[i] Attribution: Data provided by Dark Radar (https://darkradar.com){X}")
    print(f"{C}[*] Querying Dark Radar for {target}...{X}")

    try:
        with httpx.Client(timeout=30.0, headers={"User-Agent": "user-scanner", "Accept-Language": "en"}) as client:
            response = client.get(API_URL, params={"searchType": search_type, "searchValue": target})

            try:
                body = response.json()
            except ValueError:
                body = {}

            if response.status_code == 200:
                data = body.get("data") or {}
                if not data.get("found"):
                    print(f"{G}[✔] No infostealer records found for this {search_type}.{X}")
                    return

                print(f"{R}[!] THIS {search_type.upper()} APPEARS IN INFOSTEALER LOGS!{X}")
                print(f"    - Last Seen: {data.get('lastSeen') or 'Unknown'}")
                print(f"    - Stealer Family: {data.get('stealerFamily') or 'Unknown'}")
                if data.get("services"):
                    print(f"    - Saved Logins on Infected Device: {data['services']}")
                details = (data.get("source") or {}).get("details")
                if details:
                    print(f"    - Full details: {details}")
                print(
                    f"\n{Y}[!] Security Notice:{X} Change the passwords saved on the infected device, "
                    "enable 2FA and scan or reinstall the device."
                )

            elif response.status_code == 429:
                print(f"{Y}[!] {body.get('message') or 'Dark Radar daily free limit reached.'}{X}")
            else:
                print(f"{R}[✘] Dark Radar API error: HTTP {response.status_code} {body.get('message', '')}{X}")

    except Exception as e:
        print(f"{R}[✘] Error connecting to Dark Radar: {e}{X}")
