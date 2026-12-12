import html
import re
from urllib.parse import quote

from user_scanner.core.helpers import get_random_user_agent
from user_scanner.core.orchestrator import Result, generic_validate


def validate_35photo(user: str) -> Result:
    encoded_user = quote(user, safe="")
    url = f"https://35photo.pro/@{encoded_user}/"
    show_url = f"https://35photo.pro/@{user}/"

    def process(response) -> Result:
        if response.status_code == 200 and '<span title="Total photos' in response.text:
            extra: dict[str, str | int] = {}
            media: dict[str, str] = {}
            try:
                # Name
                name_match = re.search(r'<h1 class="thinFont">([^<]+)</h1>', response.text)
                if name_match:
                    extra["name"] = html.unescape(name_match.group(1).strip())
                # Location
                loc_match = re.search(r'title="Photographers from ([^"]+)"', response.text)
                if loc_match:
                    extra["country"] = html.unescape(loc_match.group(1).strip())
                city_match = re.search(
                    r'title="Photographers from the city of\s*([^"]+)"', response.text
                )
                if city_match:
                    extra["city"] = html.unescape(city_match.group(1).strip())
                # Total photos
                photos_match = re.search(
                    r'Total photos see.*?font-size:2\.6em">([0-9]+)</span>',
                    response.text,
                    re.DOTALL,
                )
                if photos_match:
                    extra["photos"] = int(photos_match.group(1))
                # Avatar
                avatar_match = re.search(
                    r'img class="avatar140"\s+src="([^"]+)"', response.text
                )
                if avatar_match:
                    media["avatar"] = avatar_match.group(1)
            except Exception:
                pass
            return Result.taken(
                extra=extra or None, media=media or None, url=show_url
            )

        if "Catalogs of professional author" in response.text or (
            response.status_code == 404 and "Page not found" in response.text
        ):
            return Result.available(url=show_url)

        return Result.error(
            f"Unexpected response status: {response.status_code}", url=show_url
        )

    headers = {"User-Agent": get_random_user_agent()}
    return generic_validate(
        url, process, show_url=show_url, headers=headers, follow_redirects=True
    )
