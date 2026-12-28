from user_scanner.core.impersonate import impersonate_request_async
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    url = "https://id.fox.com/status/v2/status"
    show_url = "https://foxnews.com"

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "x-api-key": "sVMTVogE67faKqBLOlZBVoYuay2FquzW",
        "origin": "https://www.fox.com",
        "referer": "https://www.fox.com/",
        "accept-language": "en-US,en;q=0.9",
    }

    try:
        response = await impersonate_request_async(
            url,
            method="POST",
            json={"email": email},
            headers=headers,
        )

        if response.status_code == 429:
            return Result.error("Rate limited wait for few minutes")

        if response.status_code != 200:
            return Result.error(f"HTTP Error: {response.status_code}")

        data = response.json()
        found = data.get("found")

        if found is True:
            extra = {}
            if isinstance(data.get("passwordless"), bool):
                extra["passwordless"] = str(data["passwordless"]).lower()
            return Result.taken(url=show_url, extra=extra or None)

        if found is False:
            return Result.available(url=show_url)

        return Result.error("Unexpected response body structure, report it via GitHub issues")

    except Exception as e:
        msg = str(e)
        if "timed out" in msg.lower():
            return Result.error("Request timed out! maybe region blocks")
        return Result.error(e)


async def validate_foxnews(email: str) -> Result:
    return await _check(email)
