import httpx
from user_scanner.core.helpers import AsyncClientFactory, create_async_client
from user_scanner.core.result import Result


async def _check(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    show_url = "https://eventbrite.com"
    home_url = "https://www.eventbrite.com/"
    signin_url = "https://www.eventbrite.com/signin/"
    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Accept-Language": "en,en-US;q=0.9",
    }

    try:
        async with client_factory(timeout=15.0, follow_redirects=True) as client:
            landing = await client.get(home_url, headers=headers)
            if landing.status_code == 429:
                return Result.error("Rate limited by Eventbrite", url=show_url)

            csrf_token = landing.cookies.get("csrftoken") or client.cookies.get("csrftoken")
            if not csrf_token:
                return Result.error("CSRF token not found", url=show_url)

            api_headers = {
                **headers,
                "Referer": signin_url,
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest",
                "Origin": "https://www.eventbrite.com",
                "X-CSRFToken": csrf_token,
            }
            response = await client.post(
                "https://www.eventbrite.com/api/v3/users/lookup/",
                headers=api_headers,
                json={"email": email},
            )

            if response.status_code == 429:
                return Result.error("Rate limited by Eventbrite", url=show_url)

            if response.status_code == 200:
                data = response.json()
                if data.get("exists") is True:
                    extra: dict[str, object] = {}
                    if data.get("user_id"):
                        extra["user_id"] = str(data["user_id"])
                    if data.get("is_email_verified") is not None:
                        extra["email_verified"] = bool(data["is_email_verified"])
                    methods = data.get("sign_in_methods")
                    if isinstance(methods, list) and methods:
                        extra["sign_in_methods"] = ", ".join(str(m) for m in methods)
                    return Result.taken(url=show_url, extra=extra or None)
                if data.get("exists") is False:
                    return Result.available(url=show_url)
                return Result.error(str(data), url=show_url)

            return Result.error(f"HTTP {response.status_code}", url=show_url)

    except httpx.TimeoutException:
        return Result.error("Connection timed out", url=show_url)
    except Exception as e:
        return Result.error(e, url=show_url)


async def validate_eventbrite(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    return await _check(email, client_factory=client_factory)
