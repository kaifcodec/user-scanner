import html
import re

from curl_cffi.requests.exceptions import RequestException

from user_scanner.core.impersonate import impersonate_request_async
from user_scanner.core.result import Result


async def _check(email: str) -> Result:
    show_url = "https://nytimes.com"
    # hit this first to wake up the session and grab the token
    login_url = "https://myaccount.nytimes.com/auth/enter-email?response_type=cookie&client_id=vi&redirect_uri=https%3A%2F%2Fwww.nytimes.com"
    check_url = "https://myaccount.nytimes.com/svc/lire_ui/authorize-email/check"

    try:
        init_res = await impersonate_request_async(login_url, allow_redirects=True)

        if init_res.status_code == 403:
            return Result.error("NYT blocked the initial hit (403)", url=show_url)
        if init_res.status_code != 200:
            return Result.error(
                f"Failed to access NYT login page: {init_res.status_code}",
                url=show_url,
            )

        # Digging out the auth_token from the mess of HTML/JS
        token_match = re.search(
            r'authToken(?:&quot;|"|\\")\s*:\s*(?:&quot;|"|\\")([^&"\\]+)',
            init_res.text,
        )

        if not token_match:
            return Result.error("Couldn't find the auth_token in the page", url=show_url)

        auth_token = html.unescape(token_match.group(1))

        payload = {
            "email": email,
            "abraTests": '{"AUTH_new_regilite_flow":"1_Variant","AUTH_FORGOT_PASS_LIRE":"1_Variant","AUTH_B2B_SSO":"1_Variant"}',
            "auth_token": auth_token,
            "form_view": "enterEmail",
            "environment": "production",
        }

        api_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "req-details": "[[it:lui]]",
            "Origin": "https://myaccount.nytimes.com",
            "Referer": login_url,
        }

        response = await impersonate_request_async(
            check_url,
            method="POST",
            json=payload,
            headers=api_headers,
            allow_redirects=True,
        )

        if response.status_code == 403:
            return Result.error("Bot detection triggered on the check (403)", url=show_url)

        if response.status_code == 429:
            return Result.error("Rate limited by NYT (429)", url=show_url)

        if response.status_code != 200:
            return Result.error(f"API acted up: {response.status_code}", url=show_url)

        res_data = response.json()
        data = res_data.get("data", {})
        further_action = data.get("further_action", "")

        # If it says show-login, they have an account. If show-register, they don't.
        if further_action == "show-login":
            return Result.taken(url=show_url)

        # An account whose only sign-in method is a social provider gets the
        # welcome-back screen instead of the password prompt.
        if further_action == "show-welcome-back":
            return Result.taken(
                url=show_url,
                extra={
                    "login_method": "SSO",
                    "sso_provider": data.get("provider"),
                    "sso_methods": data.get("ssoMethodsCount"),
                },
            )

        if further_action == "show-register":
            return Result.available(url=show_url)

        return Result.error(f"Got an weird action: {further_action}", url=show_url)

    except RequestException as e:
        return Result.error(e, url=show_url)
    except Exception as e:
        return Result.error(e, url=show_url)


async def validate_nytimes(email: str) -> Result:
    return await _check(email)
