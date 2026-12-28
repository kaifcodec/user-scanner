import re
import httpx

from user_scanner.core.helpers import get_random_user_agent
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    show_url = "https://www.codewars.com"
    url_new = "https://www.codewars.com/users/password/new"
    url_post = "https://www.codewars.com/users/password"

    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Origin": "https://www.codewars.com",
        "Referer": url_new,
    }

    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            r1 = await client.get(url_new, headers=headers)
            if r1.status_code == 429:
                return Result.error("Rate limited", url=show_url)
            if r1.status_code != 200:
                return Result.error(f"Failed to fetch reset form: {r1.status_code}", url=show_url)

            token_match = re.search(
                r'name=["\']csrf-token["\'] content=["\']([^"\']+)["\']', r1.text
            ) or re.search(
                r'name=["\']authenticity_token["\'] value=["\']([^"\']+)["\']', r1.text
            )
            if not token_match:
                return Result.error("Failed to extract authenticity token", url=show_url)

            csrf_token = token_match.group(1)

            payload = {
                "utf8": "✓",
                "authenticity_token": csrf_token,
                "user[email]": email,
            }

            r2 = await client.post(url_post, data=payload, headers=headers)

            if r2.status_code == 429:
                return Result.error("Rate limited", url=show_url)

            if r2.status_code in (302, 303):
                location = r2.headers.get("location", "")
                if "users/sign_in" in location or location.endswith("/"):
                    return Result.taken(url=show_url)

            if r2.status_code == 200:
                text_lower = r2.text.lower()
                if "<small>not found</small>" in text_lower or "not found" in text_lower:
                    return Result.available(url=show_url)

            return Result.error(f"Unexpected response status: {r2.status_code}", url=show_url)

    except httpx.TimeoutException:
        return Result.error("Connection timed out", url=show_url)
    except Exception as e:
        return Result.error(e, url=show_url)


async def validate_codewars(email: str) -> Result:
    """
    Codewars email validator via password reset flow.
    Loud module: triggers a reset email if the account exists.
    """
    return await _check(email)
