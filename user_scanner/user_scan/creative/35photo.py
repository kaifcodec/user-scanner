import html
import re
from urllib.parse import quote

from user_scanner.core.impersonate import impersonate_validate
from user_scanner.core.result import Result


def validate_35photo(user: str) -> Result:
    encoded_user = quote(user, safe="")
    url = f"https://35photo.pro/@{encoded_user}/"

    def process(response) -> Result:
        if (
            response.status_code == 404
            and "<title>Page not found — 35PHOTO</title>" in response.text
            and "<h1>Page not found</h1>" in response.text
        ):
            return Result.available(url=url)

        if response.status_code == 200 and "Catalogs of professional author" in response.text:
            return Result.available(url=url)

        if response.status_code == 302:
            return Result.error("35PHOTO redirected instead of returning a profile", url=url)

        if response.status_code != 200:
            return Result.error(f"Unexpected response status: {response.status_code}", url=url)

        if '<span title="Total photos' not in response.text:
            return Result.error("Unexpected response body, report it via GitHub issues.", url=url)

        extra: dict[str, object] = {}
        media: dict[str, str] = {}

        if name_match := re.search(r'<h1 class="thinFont">([^<]+)</h1>', response.text):
            extra["name"] = html.unescape(name_match.group(1)).strip()
        if loc_match := re.search(r'title="Photographers from ([^"]+)"', response.text):
            extra["country"] = html.unescape(loc_match.group(1)).strip()
        if city_match := re.search(
            r'title="Photographers from the city of\s*([^"]+)"', response.text
        ):
            extra["city"] = html.unescape(city_match.group(1)).strip()
        if photos_match := re.search(
            r'Total photos see.*?font-size:2\.6em">([0-9]+)</span>',
            response.text,
            re.DOTALL,
        ):
            extra["photos"] = int(photos_match.group(1))
        if avatar_match := re.search(r'img class="avatar140"\s+src="([^"]+)"', response.text):
            media["avatar"] = avatar_match.group(1)

        return Result.taken(extra=extra, media=media, url=url)

    return impersonate_validate(url, process, show_url=url, allow_redirects=False)
