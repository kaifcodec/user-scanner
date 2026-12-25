from user_scanner.core.helpers import AsyncClientFactory, create_async_client
from user_scanner.core.result import Result

URL = "https://www.womanlog.com/womanlogweb/service/sessions_v1"
SHOW_URL = "https://womanlog.com"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Content-Type": "application/json",
    "Origin": "https://www.womanlog.com",
    "Referer": "https://www.womanlog.com/webapp/en/login",
}


async def _check(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    payload = {
        "email": email,
        "password": "dummy_password_xyz123",
        "accountType": "NATIVE",
    }

    async with client_factory(http2=True) as client:
        try:
            response = await client.post(URL, json=payload, headers=HEADERS, timeout=6.0)

            if response.status_code == 429:
                return Result.error("Rate limited", url=SHOW_URL)

            # Web endpoint answers 401 for both cases, body tells which.
            if response.status_code in (200, 401):
                try:
                    data = response.json()
                except ValueError:
                    return Result.error("Non-JSON response, report it via GitHub issues", url=SHOW_URL)

                code = data.get("errorCode") if isinstance(data, dict) else None
                if code == "INCORRECT_PASSWORD":
                    return Result.taken(url=SHOW_URL)
                if code == "EMAIL_NOT_VALIDATED":
                    return Result.taken(url=SHOW_URL)   # account exists, just unverified
                if code == "EMAIL_NOT_FOUND":
                    return Result.available(url=SHOW_URL)

                return Result.error(
                    f"Unexpected errorCode {code!r}, report it via GitHub issues",
                    url=SHOW_URL,
                )

            return Result.error(
                f"Unexpected response status: {response.status_code}, report it via GitHub issues",
                url=SHOW_URL,
            )

        except Exception as e:
            return Result.error(e, url=SHOW_URL)


async def validate_womanlog(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    """
    WomanLog email validator.
    Uses web login endpoint sessions_v1 (JSON). INCORRECT_PASSWORD = registered,
    EMAIL_NOT_FOUND = not registered.
    """
    return await _check(email, client_factory=client_factory)
