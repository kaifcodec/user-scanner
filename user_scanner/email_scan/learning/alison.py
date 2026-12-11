import re

from curl_cffi.requests.exceptions import RequestException

from user_scanner.core.impersonate import impersonate_request_async
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    show_url = "https://alison.com"
    url = "https://alison.com/register"

    try:
        init_res = await impersonate_request_async(url, allow_redirects=True)
        if init_res.status_code == 429:
            return Result.error("Rate limited by Alison", url=show_url)
        if init_res.status_code != 200:
            return Result.error(
                f"Failed to load Alison register page (HTTP {init_res.status_code})",
                url=show_url,
            )

        token_match = re.search(r'name="_token"\s+value="([^"]+)"', init_res.text)
        if not token_match:
            return Result.error("Unable to extract CSRF token from Alison", url=show_url)

        payload = {
            "_token": token_match.group(1),
            "firstname": "The",
            "lastname": "SilentSowrd",
            "signup_email": email,
            "signup_password": "",
            "signup_tc_social": "1",
            "current": "https://alison.com",
            "route_name": "site.home",
        }

        response = await impersonate_request_async(
            url,
            method="POST",
            data=payload,
            headers={
                "Origin": show_url,
                "Referer": url,
            },
            allow_redirects=True,
        )
        if response.status_code == 429:
            return Result.error("Rate limited by Alison", url=show_url)
        if response.status_code != 200:
            return Result.error(
                f"Unexpected response status: {response.status_code}",
                url=show_url,
            )

        body = response.text
        if "The signup email has already been taken" in body:
            return Result.taken(url=show_url)

        if 'id="emailNew"' in body:
            return Result.available(url=show_url)

        return Result.error("Unexpected response body, report it on github", url=show_url)

    except RequestException as e:
        return Result.error(e, url=show_url)
    except Exception as e:
        return Result.error(e, url=show_url)


async def validate_alison(email: str) -> Result:
    return await _check(email)
