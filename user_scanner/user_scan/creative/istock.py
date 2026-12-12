import html
import re
from urllib.parse import quote

from user_scanner.core.impersonate import impersonate_validate
from user_scanner.core.result import Result


def validate_istock(user: str) -> Result:
    encoded_user = quote(user, safe="")
    url = f"https://www.istockphoto.com/portfolio/{encoded_user}"

    def process(response) -> Result:
        status = response.status_code
        text = response.text

        if (
            status == 200
            and 'data-testid="gallery-zero-assets"' in text
            and "Sorry, your search returned zero results" in text
        ):
            return Result.available(url=url)

        if status == 404 and "Page not found" in text:
            return Result.available(url=url)

        if status != 200:
            return Result.error(f"Unexpected response status {status}", url=url)

        if '"collectionName"' not in text:
            return Result.error("Could not verify iStock portfolio response", url=url)

        extra: dict[str, str] = {}
        if member_name := re.search(r'"contributorMemberName"\s*:\s*"([^"]+)"', text):
            member = html.unescape(member_name.group(1)).strip()
            if member.casefold() != user.casefold():
                return Result.error("Profile response did not match the requested username", url=url)
            extra["username"] = member
        if display_name := re.search(r'"contributorDisplayName"\s*:\s*"([^"]+)"', text):
            if name := html.unescape(display_name.group(1)).strip():
                extra["name"] = name
        if count := re.search(r'data-testid="sanitizedString"[^>]*>([^<]+)<', text):
            extra["assets"] = html.unescape(count.group(1)).strip()

        return Result.taken(extra=extra, url=url)

    return impersonate_validate(
        url,
        process,
        show_url=url,
        allow_redirects=True,
    )
