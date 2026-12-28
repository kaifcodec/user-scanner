from user_scanner.core.impersonate import impersonate_request_async
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    url = "https://api.x.com/i/users/email_available.json"
    show_url = "https://x.com"
    params = {"email": email}
    headers = {
        "Accept": "application/json",
        "Origin": "https://x.com",
        "Referer": "https://x.com/",
    }

    try:
        response = await impersonate_request_async(
            url, "GET", params=params, headers=headers, timeout=15.0
        )

        if response.status_code == 429:
            return Result.error("Rate limited wait for few minutes or use '-d' flag", url=show_url)

        if response.status_code != 200:
            return Result.error(f"Unexpected response status: {response.status_code}", url=show_url)

        data = response.json()
        if not isinstance(data, dict):
            return Result.error("Unexpected response structure", url=show_url)

        taken_bool = data.get("taken")

        if taken_bool is True:
            return Result.taken(url=show_url)
        elif taken_bool is False:
            return Result.available(url=show_url)
        else:
            return Result.error("Unexpected error, report it via GitHub issues", url=show_url)

    except Exception as e:
        return Result.error(e, url=show_url)


async def validate_x(email: str) -> Result:
    return await _check(email)
