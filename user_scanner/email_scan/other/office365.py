import httpx

from user_scanner.core.helpers import get_global_timeout, get_proxy, get_random_user_agent
from user_scanner.core.result import Result

# IfExistsResult values, as answered to the Microsoft sign-in page.
WORK_ACCOUNT = 0
NO_ACCOUNT = 1
PERSONAL_ACCOUNT = 5
BOTH_ACCOUNTS = 6


async def _check(email: str) -> Result:
    url = "https://login.microsoftonline.com/common/GetCredentialType"
    show_url = "https://office365.com"

    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "application/json",
    }
    payload = {"username": email, "isOtherIdpSupported": True}

    try:
        async with httpx.AsyncClient(
            timeout=get_global_timeout() or 15.0,
            proxy=get_proxy(),
            follow_redirects=False,
        ) as client:
            r = await client.post(url, json=payload, headers=headers)

        if r.status_code == 403:
            return Result.error("Caught by WAF or IP Block (403)", url=show_url)

        if r.status_code == 429:
            return Result.error("Rate limited (429)", url=show_url)

        if r.status_code != 200:
            return Result.error(f"Unexpected response status: {r.status_code}", url=show_url)

        data = r.json()
        if not isinstance(data, dict):
            return Result.error("Unexpected response body, report it via GitHub issues", url=show_url)

        err = data.get("error")
        if isinstance(err, dict):
            detail = err.get("message") or err.get("code") or "unknown error"
            return Result.error(f"Microsoft error: {detail}", url=show_url)

        exists = data.get("IfExistsResult")
        if type(exists) is not int:
            return Result.error("Unexpected response body, report it via GitHub issues", url=show_url)

        if exists == PERSONAL_ACCOUNT:
            return Result.taken(extra={"account_type": "personal"}, url=show_url)

        if exists == BOTH_ACCOUNTS:
            return Result.taken(extra={"account_type": "work or school, personal"}, url=show_url)

        # Federated domains answer 0 for any address, the sign-in happens elsewhere.
        creds = data.get("Credentials")
        if isinstance(creds, dict) and creds.get("FederationRedirectUrl"):
            return Result.error("Federated domain, Microsoft can't confirm the account", url=show_url)

        # 0 and 1 are only reliable when the answer isn't flagged as throttled.
        throttle = data.get("ThrottleStatus")
        if type(throttle) is not int or throttle != 0:
            return Result.error("Microsoft gave no reliable answer for this address", url=show_url)

        if exists == WORK_ACCOUNT:
            return Result.taken(extra={"account_type": "work or school"}, url=show_url)

        if exists == NO_ACCOUNT:
            return Result.available(url=show_url)

        return Result.error("Unexpected response body, report it via GitHub issues", url=show_url)

    except httpx.ConnectTimeout:
        return Result.error("Connection timed out", url=show_url)

    except httpx.ReadTimeout:
        return Result.error("Server took too long to respond", url=show_url)

    except Exception as e:
        return Result.error(e, url=show_url)


async def validate_office365(email: str) -> Result:
    return await _check(email)
