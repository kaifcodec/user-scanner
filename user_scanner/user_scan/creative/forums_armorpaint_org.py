import html
import re
from urllib.parse import quote

from user_scanner.core.helpers import get_random_user_agent
from user_scanner.core.orchestrator import Result, generic_validate

_BASE_URL = "https://forums.armorpaint.org"


def _clean(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def validate_forums_armorpaint_org(user: str) -> Result:
    encoded_user = quote(user, safe="")
    url = f"{_BASE_URL}/u/{encoded_user}"
    show_url = f"{_BASE_URL}/u/{user}"

    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    def process(response) -> Result:
        text = response.text
        if response.status_code == 404:
            if "<title>Page Not Found - ArmorPaint Forums</title>" in text:
                return Result.available(url=show_url)
            return Result.error("ArmorPaint 404 response missing expected marker", url=show_url)

        if response.status_code == 200 and '<section class="user-profile">' in text:
            heading_match = re.search(
                r'<div class="user-profile-names">\s*<h1>([^<]+)',
                text,
                re.DOTALL,
            )
            if not heading_match:
                return Result.error("ArmorPaint profile missing username heading", url=show_url)

            found_name = html.unescape(heading_match.group(1).strip())
            if found_name.casefold() != user.casefold():
                return Result.error("ArmorPaint returned a different user", url=show_url)

            extra: dict[str, str] = {"username": found_name}
            media: dict[str, str] = {}

            if 'class="admin-badge"' in text:
                extra["role"] = "Admin"

            bio_match = re.search(r'<div class="bio cooked">(.*?)</div>', text, re.DOTALL)
            if bio_match:
                bio = _clean(bio_match.group(1))
                if bio:
                    extra["bio"] = bio

            website_match = re.search(
                r'<div class="user-profile-location">.*?<a[^>]+href="([^"]+)"',
                text,
                re.DOTALL,
            )
            if website_match:
                extra["website"] = html.unescape(website_match.group(1).strip())

            for label, key in (("Joined", "joined"), ("Last Post", "last_post"), ("Seen", "seen")):
                stat_match = re.search(
                    rf"<dt>{label}</dt>\s*<dd(?:\s+title=\"([^\"]+)\")?[^>]*>([^<]*)</dd>",
                    text,
                )
                if stat_match:
                    val = (stat_match.group(1) or stat_match.group(2)).strip()
                    if val:
                        extra[key] = html.unescape(val)

            avatar_match = re.search(
                r'<div class="user-profile-avatar">\s*<img[^>]+class="avatar"[^>]+src="([^"]+)"',
                text,
            )
            if avatar_match:
                src = avatar_match.group(1).strip()
                media["avatar"] = f"{_BASE_URL}{src}" if src.startswith("/") else src

            return Result.taken(
                url=show_url, extra=extra or None, media=media or None
            )

        return Result.error(f"Unexpected status code: {response.status_code}", url=show_url)

    return generic_validate(url, process, headers=headers, show_url=show_url, follow_redirects=True)
