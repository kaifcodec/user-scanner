from user_scanner.core.impersonate import impersonate_request_async
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    show_url = "https://hubspot.com"
    headers = {
        "content-type": "application/json",
        "origin": "https://app.hubspot.com",
        "referer": "https://app.hubspot.com/",
        "accept-language": "en-US,en;q=0.9",
    }

    try:
        payload = {
            "email": email,
            "password": "",
            "rememberLogin": False,
        }

        response = await impersonate_request_async(
            "https://api.hubspot.com/login-api/v1/login",
            method="POST",
            headers=headers,
            json=payload,
            timeout=15.0,
        )

        # HubSpot returns 400 (INVALID_PASSWORD / INVALID_USER) or 403 (PASSWORD_DEPRECATED)
        if response.status_code in (400, 403):
            try:
                data = response.json()
            except Exception:
                return Result.error(f"HTTP {response.status_code}", url=show_url)

            status = data.get("status")
            if status in ("INVALID_PASSWORD", "PASSWORD_DEPRECATED"):
                return Result.taken(url=show_url)
            if status == "INVALID_USER":
                return Result.available(url=show_url)
            return Result.error(f"Unexpected status: {status or response.status_code}", url=show_url)

        return Result.error(f"HTTP {response.status_code}", url=show_url)

    except Exception as e:
        return Result.error(str(e), url=show_url)


async def validate_hubspot(email: str) -> Result:
    return await _check(email)
