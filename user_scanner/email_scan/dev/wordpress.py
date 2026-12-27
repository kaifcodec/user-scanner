import httpx
from user_scanner.core.helpers import AsyncClientFactory, create_async_client
from user_scanner.core.result import Result


async def _check(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    show_url = "https://wordpress.com"
    url = f"https://public-api.wordpress.com/rest/v1.1/users/{email}/auth-options"

    params = {
        'http_envelope': "1"
    }

    headers = {
        'User-Agent': "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36",
        'Accept': "application/json",
        'sec-ch-ua-platform': '"Linux"',
        'sec-ch-ua': '"Not(A:Brand";v="8", "Chromium";v="144", "Google Chrome";v="144"',
        'sec-ch-ua-mobile': "?0",
        'sec-fetch-site': "same-origin",
        'sec-fetch-mode': "cors",
        'sec-fetch-dest': "empty",
        'referer': "https://public-api.wordpress.com/wp-admin/rest-proxy/?v=2.0",
        'accept-language': "en-US,en;q=0.9",
    }

    try:
        async with client_factory(timeout=15.0) as client:
            response = await client.get(url, params=params, headers=headers)

            if response.status_code != 200:
                return Result.error(f"WordPress API returned status {response.status_code}")

            data = response.json()

            inner_code = data.get("code")
            body = data.get("body", {})
            inner_error = body.get("error")

            if inner_code == 200:
                return Result.taken(url=show_url)

            # WordPress.com answers 403 email_login_not_allowed only for an
            # address that maps to a real account whose owner must sign in with
            # their username; an unknown address 404s instead.
            if inner_code == 403 and inner_error == "email_login_not_allowed":
                return Result.taken(
                    url=show_url, extra={"login_method": "username only"}
                )

            if inner_code == 404 and inner_error == "unknown_user":
                return Result.available(url=show_url)

            error_msg = body.get("message", "Unknown API response")
            return Result.error(f"WordPress Error: {error_msg}")

    except httpx.TimeoutException:
        return Result.error("Connection timed out")
    except Exception as e:
        return Result.error(str(e))


async def validate_wordpress(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    return await _check(email, client_factory=client_factory)
