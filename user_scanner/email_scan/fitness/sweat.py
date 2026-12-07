import httpx
from user_scanner.core.helpers import get_global_timeout, get_proxy
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    url = "https://auth.sweat.com/login"
    show_url = "https://sweat.com"

    payload = {
        "email": email,
        "password": "dummy_password_xyz123",
        "client_id": "bnJ1JkobyIfxrmZEq2SZQ3skbua-xxqLXHcCVxa9Kgs",
    }

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://app.sweat.com",
        "Referer": "https://app.sweat.com/",
    }

    async with httpx.AsyncClient(
        http2=True,
        timeout=get_global_timeout() or 15.0,
        proxy=get_proxy(),
    ) as client:
        try:
            response = await client.post(url, json=payload, headers=headers)

            if response.status_code == 429:
                return Result.error("Rate limited", url=show_url)

            if response.status_code == 422:
                data = response.json()
                reasons = data.get("reason")
                if isinstance(reasons, list):
                    reason_text = " ".join(str(r) for r in reasons).lower()
                else:
                    reason_text = str(reasons or "").lower()

                if "password is incorrect" in reason_text:
                    return Result.taken(url=show_url)

                if (
                    "couldn’t find an account" in reason_text
                    or "couldn't find an account" in reason_text
                ):
                    return Result.available(
                        reason="Target may have an OAuth-only registered account (Apple, Google, or Facebook)",
                        url=show_url,
                    )

            return Result.error(
                f"Unexpected response status: {response.status_code}, report it via GitHub issues",
                url=show_url,
            )

        except Exception as e:
            return Result.error(e, url=show_url)


async def validate_sweat(email: str) -> Result:
    """
    Sweat fitness app email validator.
    Checks the Sweat web authentication endpoint with a dummy password.
    """
    return await _check(email)
