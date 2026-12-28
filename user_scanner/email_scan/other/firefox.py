from user_scanner.core.impersonate import impersonate_request_async
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    url = "https://api.accounts.firefox.com/v1/account/status"
    show_url = "https://firefox.com"

    payload = {
        "email": email
    }

    headers = {
        "Origin": "https://accounts.firefox.com",
        "Referer": "https://accounts.firefox.com/",
    }

    try:
        response = await impersonate_request_async(
            url, "POST", json=payload, headers=headers, timeout=15.0
        )

        if response.status_code == 403:
            return Result.error("Caught by WAF or IP Block (403)", url=show_url)

        if response.status_code == 429:
            return Result.error("Rate limited by Firefox (429)", url=show_url)

        if response.status_code != 200:
            return Result.error(f"HTTP Error: {response.status_code}", url=show_url)

        data = response.json()
        if not isinstance(data, dict):
            return Result.error("Unexpected response body format", url=show_url)

        exists = data.get("exists")
        if exists is True:
            return Result.taken(url=show_url)
        elif exists is False:
            return Result.available(url=show_url)

        return Result.error("Unexpected response body structure", url=show_url)

    except Exception as e:
        msg = str(e)
        if "timed out" in msg.lower() or "timeout" in msg.lower():
            return Result.error("Connection timed out! maybe region blocks", url=show_url)
        return Result.error(e, url=show_url)

async def validate_firefox(email: str) -> Result:
    return await _check(email)
