import json
import re
from urllib.parse import quote

from user_scanner.core.helpers import get_random_user_agent
from user_scanner.core.orchestrator import Result, generic_validate


def validate_istock(user: str) -> Result:
    encoded_user = quote(user, safe="")
    url = f"https://www.istockphoto.com/portfolio/{encoded_user}"
    show_url = f"https://www.istockphoto.com/portfolio/{user}"
    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    def process(response) -> Result:
        if response.status_code != 200:
            return Result.error(f"Unexpected response status {response.status_code}", url=show_url)

        match = re.search(
            r'<script[^>]*type="application/json"[^>]*>(.*?)</script>',
            response.text,
            re.DOTALL,
        )
        if not match:
            return Result.error("iStock response missing portfolio state JSON", url=show_url)

        try:
            data = json.loads(match.group(1))
        except json.JSONDecodeError:
            return Result.error("Invalid iStock portfolio state JSON", url=show_url)

        gallery = data.get("search", {}).get("gallery")
        if not isinstance(gallery, dict) or "totalNumberOfResults" not in gallery:
            return Result.error("Unexpected iStock gallery payload", url=show_url)

        total = gallery.get("totalNumberOfResults")
        assets = gallery.get("assets") or []

        if total == 0 and not assets:
            return Result.available(url=show_url)

        if isinstance(total, int) and total > 0 and assets:
            first_asset = assets[0] if isinstance(assets[0], dict) else {}
            member_name = str(first_asset.get("contributorMemberName") or "")
            if member_name and member_name.casefold() != user.casefold():
                return Result.error("iStock returned a different contributor", url=show_url)

            extra: dict[str, str | int] = {"total_assets": total}
            display_name = first_asset.get("contributorDisplayName")
            if display_name:
                extra["name"] = str(display_name)
            return Result.taken(extra=extra, url=show_url)

        return Result.error(f"Unexpected response status {response.status_code}", url=show_url)

    return generic_validate(
        url,
        process,
        headers=headers,
        show_url=show_url,
        follow_redirects=True,
    )
