from urllib.parse import quote

from user_scanner.core.helpers import get_random_user_agent
from user_scanner.core.orchestrator import generic_validate
from user_scanner.core.result import Result


def validate_hive_blog(user: str) -> Result:
    """Validate a username on Hive Blog (hive.blog) via Hive JSON-RPC API."""
    account = user.strip().lower()
    encoded_user = quote(account, safe="")
    show_url = f"https://hive.blog/@{encoded_user}"
    api_url = "https://api.hive.blog"
    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "application/json",
    }
    payload = {
        "jsonrpc": "2.0",
        "method": "bridge.get_profile",
        "params": {"account": account},
        "id": 1,
    }

    def process(response) -> Result:
        if response.status_code != 200:
            return Result.error(f"Unexpected response status: {response.status_code}", url=show_url)

        try:
            data = response.json()
        except ValueError:
            return Result.error("Failed to parse Hive API JSON response", url=show_url)

        if not isinstance(data, dict):
            return Result.error("Unexpected Hive API response shape", url=show_url)

        error_obj = data.get("error")
        if isinstance(error_obj, dict):
            message = str(error_obj.get("message") or "")
            if "account does not exist" in message.lower():
                return Result.available(url=show_url)
            if "invalid account" in message.lower():
                return Result.available("Invalid Hive username format", url=show_url)
            return Result.error(f"Hive API error: {message or 'unknown error'}", url=show_url)

        user_info = data.get("result")
        if not isinstance(user_info, dict) or str(user_info.get("name", "")).casefold() != account.casefold():
            return Result.error("Profile response did not match the requested username", url=show_url)

        metadata = ((user_info.get("metadata") or {}).get("profile")) or {}
        stats = user_info.get("stats") or {}

        extra: dict[str, object] = {}
        media: dict[str, str] = {}

        if user_info.get("id") is not None:
            extra["id"] = user_info["id"]
        if name := str(metadata.get("name") or "").strip():
            extra["name"] = name
        if about := str(metadata.get("about") or "").strip():
            extra["about"] = about
        if website := str(metadata.get("website") or "").strip():
            extra["website"] = website
        if location := str(metadata.get("location") or "").strip():
            extra["location"] = location

        if avatar := str(metadata.get("profile_image") or "").strip():
            media["avatar"] = avatar
        if banner := str(metadata.get("cover_image") or "").strip():
            media["banner"] = banner

        for stat_key in ("followers", "following"):
            if (val := stats.get(stat_key)) is not None:
                extra[stat_key] = val

        for key in ("post_count", "reputation", "created", "active"):
            if (val := user_info.get(key)) is not None and val != "":
                extra[key] = val

        return Result.taken(extra=extra, media=media, url=show_url)

    return generic_validate(
        api_url,
        process,
        method="POST",
        json=payload,
        headers=headers,
        show_url=show_url,
    )
