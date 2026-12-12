from urllib.parse import quote

from user_scanner.core.helpers import get_random_user_agent
from user_scanner.core.orchestrator import generic_validate
from user_scanner.core.result import Result


def validate_spatial(user: str) -> Result:
    """Validate a 3D creator profile on Spatial (spatial.io)."""
    encoded_user = quote(user, safe="")
    api_url = "https://api.spatial.io/users/v1/profile"
    show_url = f"https://www.spatial.io/@{encoded_user}"
    headers = {
        "User-Agent": get_random_user_agent(),
        "Accept": "application/json",
    }

    def process(response) -> Result:
        if response.status_code == 404:
            try:
                data = response.json()
                errors = data.get("errors") if isinstance(data, dict) else None
                if (
                    isinstance(errors, list)
                    and any(
                        isinstance(err, dict) and err.get("code") == "PROFILE_NOT_FOUND"
                        for err in errors
                    )
                ):
                    return Result.available(url=show_url)
            except ValueError:
                pass
            return Result.error("Unexpected Spatial 404 response", url=show_url)

        if response.status_code != 200:
            return Result.error(f"Unexpected response status: {response.status_code}", url=show_url)

        try:
            data = response.json()
        except ValueError:
            return Result.error("Failed to parse Spatial profile JSON", url=show_url)

        if not isinstance(data, dict) or not data.get("username"):
            return Result.error("Unexpected Spatial profile payload", url=show_url)

        if str(data["username"]).casefold() != user.casefold():
            return Result.error("Profile response did not match the requested username", url=show_url)

        extra: dict[str, object] = {}
        media: dict[str, str] = {}

        for src, dst in (
            ("userID", "id"),
            ("username", "username"),
            ("displayName", "name"),
            ("about", "bio"),
            ("accountType", "account_type"),
            ("linkWebsite", "website"),
        ):
            if value := data.get(src):
                extra[dst] = value

        if data.get("isPrivate") is True:
            extra["private"] = True

        for src, dst in (
            ("numFollowers", "followers"),
            ("numFollowing", "following"),
            ("numSpaces", "spaces"),
        ):
            if isinstance(val := data.get(src), int):
                extra[dst] = val

        for social_key, field in (
            ("twitter", "Twitter"),
            ("instagram", "Instagram"),
            ("opensea", "Opensea"),
            ("discord", "Discord"),
            ("linkedin", "Linkedin"),
            ("tiktok", "Tiktok"),
            ("facebook", "Facebook"),
        ):
            val = data.get(f"link{field}") or data.get(f"username{field}")
            if val:
                extra[social_key] = val

        if avatar := data.get("avatarImageURL"):
            if "default" not in str(avatar).lower():
                media["avatar"] = str(avatar)
        if banner := data.get("bannerURL"):
            media["banner"] = str(banner)

        return Result.taken(extra=extra, media=media, url=show_url)

    return generic_validate(
        api_url,
        process,
        method="POST",
        json={"username": user},
        headers=headers,
        show_url=show_url,
    )
