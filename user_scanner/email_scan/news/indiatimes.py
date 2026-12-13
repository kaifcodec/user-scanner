import httpx
from user_scanner.core.helpers import AsyncClientFactory, create_async_client
import json
from user_scanner.core.result import Result


async def _check(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    show_url = "https://timesofindia.com"
    url = "https://jsso.indiatimes.com/sso/crossapp/identity/web/checkUserExists"

    payload = {
        "identifier": email
    }

    headers = {
        'User-Agent': "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Mobile Safari/537.36",
        'Content-Type': "application/json",
        'sdkversion': "0.8.1",
        'channel': "toi",
        'platform': "WAP",
        'Origin': "https://timesofindia.indiatimes.com",
        'Referer': "https://timesofindia.indiatimes.com/",
    }

    try:

        async with client_factory(timeout=15.0) as client:
            response = await client.post(url, content=json.dumps(payload), headers=headers)

            response.raise_for_status()
            data = response.json()

            user_status = data.get("data", {}).get("status", "")

            if user_status == "VERIFIED_EMAIL":
                return Result.taken(url=show_url)

            elif user_status == "UNREGISTERED_EMAIL":
                return Result.available(url=show_url)
            elif user_status == "UNVERIFIED_EMAIL":
                return Result.taken(url=show_url, extra={"email": "unverified"})

            return Result.error("Unexpected response body, report it on github")

    except httpx.ConnectTimeout:
        return Result.error("Connection timed out! maybe region blocks")
    except httpx.ReadTimeout:
        return Result.error("Server took too long to respond (Read Timeout)")
    except Exception as e:
        return Result.error(e)


async def validate_indiatimes(email: str, client_factory: AsyncClientFactory = create_async_client) -> Result:
    return await _check(email, client_factory=client_factory)
