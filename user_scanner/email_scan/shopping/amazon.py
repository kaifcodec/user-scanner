from html import unescape
import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin

from curl_cffi.requests import AsyncSession

from user_scanner.core.helpers import get_global_timeout, get_proxy
from user_scanner.core.result import Result

_SHOW_URL = "https://www.amazon.com"
_IMPERSONATE = "chrome136"
# US (.com) enforces a /nojavascript interstitial; .ca and .de share Amazon's global /ax/claim identity backend.
_MARKETPLACES: List[Tuple[str, str]] = [
    ("www.amazon.ca", "caflex"),
    ("www.amazon.de", "deflex"),
]
_EMAIL_INPUT_RE = re.compile(r'<input[^>]*id="ap_email_login"[^>]*name="([^"]+)"', re.IGNORECASE)
_NO_ACCOUNT_TOKEN = "Looks like you're new to Amazon"


def _build_signin_url(domain: str, assoc_handle: str) -> str:
    return (
        f"https://{domain}/ap/signin"
        "?openid.pape.max_auth_age=0"
        f"&openid.return_to=https%3A%2F%2F{domain}%2F%3Fref_%3Dnav_ya_signin"
        "&openid.identity=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0%2Fidentifier_select"
        f"&openid.assoc_handle={assoc_handle}"
        "&openid.mode=checkid_setup"
        "&openid.claimed_id=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0%2Fidentifier_select"
        "&openid.ns=http%3A%2F%2Fspecs.openid.net%2Fauth%2F2.0"
    )


def _extract_form_fields(html_body: str) -> Dict[str, str]:
    fields: Dict[str, str] = {}
    for tag in re.finditer(r"<input\s[^>]*>", html_body, re.IGNORECASE):
        tag_str = tag.group(0)
        name = re.search(r'name=["\']([^"\']*)["\']', tag_str, re.IGNORECASE)
        if not name:
            continue
        value = re.search(r'value=["\']([^"\']*)["\']', tag_str, re.IGNORECASE)
        fields[name.group(1)] = unescape(value.group(1)) if value else ""
    return fields


def _is_captcha(html_body: str, url: str = "") -> bool:
    lower = html_body.lower()
    return (
        "/nojavascript" in url
        or "/aaut/verify" in url
        or "aamationtoken" in url.lower()
        or "validatecaptcha" in lower
        or any(
            marker in lower
            for marker in ("type the characters you see in this image", "robot check")
        )
    )


def _extract_form_action(html_body: str, base_url: str) -> Optional[str]:
    """Find the signIn or claim form action regardless of attribute order."""
    for form_tag in re.finditer(r"<form\s[^>]*>", html_body, re.IGNORECASE):
        tag = form_tag.group(0)
        action_match = re.search(r'action=["\']([^"\']*)["\']', tag, re.IGNORECASE)
        if not action_match:
            continue
        action = unescape(action_match.group(1))
        name_match = re.search(r'name=["\']([^"\']*)["\']', tag, re.IGNORECASE)
        id_match = re.search(r'id=["\']([^"\']*)["\']', tag, re.IGNORECASE)
        if (
            (name_match and name_match.group(1).lower() == "signin")
            or (id_match and id_match.group(1).lower() == "ap_login_form")
            or "/ap/signin" in action
            or "/ax/claim" in action
        ):
            return urljoin(base_url, action)
    return None


async def _probe_marketplace(
    domain: str, assoc_handle: str, email: str, proxy: Optional[str], timeout: float
) -> Tuple[Optional[Result], Optional[str]]:
    signin_url = _build_signin_url(domain, assoc_handle)
    origin = f"https://{domain}"
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    async with AsyncSession(
        impersonate=_IMPERSONATE,  # type: ignore[arg-type]
        proxy=proxy,
        timeout=timeout,
    ) as client:
        resp = await client.get(signin_url, headers=headers, allow_redirects=True)
        resp_url = resp.url or signin_url
        body = resp.text

        if _is_captcha(body, resp_url):
            return None, f"CAPTCHA / verification challenge on {domain}"
        if resp.status_code != 200:
            return None, f"Failed to load sign-in page on {domain}: HTTP {resp.status_code}"

        data = _extract_form_fields(body)
        post_url = _extract_form_action(body, resp_url)
        if not data or not post_url:
            return None, f"Could not extract form fields on {domain}"

        login_field = "email"
        if 'id="ap_email_login"' in body:
            if email_match := _EMAIL_INPUT_RE.search(body):
                login_field = email_match.group(1)
        data[login_field] = email

        post_resp = await client.post(
            post_url,
            data=data,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": resp_url,
                "Origin": origin,
                **headers,
            },
            allow_redirects=True,
        )

    res_text = post_resp.text
    post_url_final = post_resp.url or ""

    if post_resp.status_code == 429:
        return None, f"Rate limited on {domain}"
    if _is_captcha(res_text, post_url_final):
        return None, f"Verification challenge after submit on {domain}"
    if post_resp.status_code not in (200, 302):
        return None, f"Unexpected HTTP {post_resp.status_code} on {domain}"

    if 'id="ap_email_login"' in res_text and "SIGNIN_CLAIM_COLLECT" in res_text:
        return None, f"Amazon returned claim input form without verdict on {domain}"

    # Check unregistered markers first: /ax/claim pages may contain password inputs inside create-account flows
    if (
        'id="create-account-form"' in res_text
        or 'id="auth-create-account-button"' in res_text
        or 'id="createAccount"' in res_text
        or _NO_ACCOUNT_TOKEN in res_text
        or "cannot find an account" in res_text.lower()
        or "/claim/intent" in post_url_final
    ):
        return Result.available(url=_SHOW_URL), None

    if (
        'id="auth-password-missing-alert"' in res_text
        or 'name="appAction" value="SIGNIN_PWD_COLLECT"' in res_text
        or "/claim/auth" in post_url_final
        or (
            'id="auth-email-claim"' in res_text
            and (
                'id="ap_password"' in res_text
                or 'id="auth-signin-button"' in res_text
                or 'id="auth-signin-via-passkey-section"' in res_text
            )
        )
    ):
        return Result.taken(url=_SHOW_URL), None

    return None, f"Unrecognized Amazon sign-in response on {domain}"


async def _check(email: str) -> Result:
    """Probe Amazon's unified global sign-in flow using Chrome TLS impersonation."""
    timeout = min(float(get_global_timeout() or 15.0), 10.0)
    last_error = "Amazon check failed"

    for domain, assoc_handle in _MARKETPLACES:
        try:
            proxy = get_proxy()
            res, err = await _probe_marketplace(domain, assoc_handle, email, proxy, timeout)
            if res is not None:
                return res
            if err:
                last_error = err
        except Exception as e:
            last_error = str(e)

    return Result.error(last_error, url=_SHOW_URL)


async def validate_amazon(email: str) -> Result:
    return await _check(email)
