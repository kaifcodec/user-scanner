from urllib.parse import quote

from user_scanner.core.orchestrator import generic_validate
from user_scanner.core.result import Result


def validate_stackb(user: str) -> Result:
    encoded_user = quote(user, safe="")
    url = f"https://stackb.net/api/v1/profiles/{encoded_user}"
    show_url = f"https://stackb.net/@{encoded_user}"

    def process(response) -> Result:
        if response.status_code == 404:
            try:
                data = response.json()
            except ValueError:
                return Result.error("Unexpected 404 response body")
            if isinstance(data, dict) and data.get("code") == "not_found":
                return Result.available()
            return Result.error("Unexpected 404 response body")

        if response.status_code != 200:
            return Result.error(f"Unexpected profile status: {response.status_code}")

        try:
            payload = response.json()
        except ValueError:
            return Result.error("Failed to parse JSON profile response")

        profile = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(profile, dict) or not profile.get("username"):
            return Result.error("Unexpected profile response")

        if str(profile["username"]).casefold() != user.casefold():
            return Result.error("Profile response did not match the requested username")

        extra: dict[str, object] = {}
        media: dict[str, str] = {}

        for src, dst in (
            ("id", "id"),
            ("username", "username"),
            ("display_name", "display_name"),
            ("name", "name"),
            ("bio", "bio"),
            ("sex", "gender"),
            ("age", "age"),
            ("region", "region"),
            ("website", "website"),
            ("online_at", "last_seen"),
        ):
            value = profile.get(src)
            if value not in (None, ""):
                extra[dst] = value

        for flag, dst in (
            ("is_verified", "verified"),
            ("is_plus", "plus"),
            ("is_team", "team"),
            ("is_bot", "bot"),
            ("is_online", "online"),
        ):
            if profile.get(flag):
                extra[dst] = True

        counts = profile.get("counts")
        if isinstance(counts, dict):
            for key in ("followers", "follows", "highlights"):
                val = counts.get(key)
                if isinstance(val, int):
                    extra[key] = val

        game_profiles = profile.get("game_profiles")
        if isinstance(game_profiles, list):
            games = []
            for gp in game_profiles:
                if not isinstance(gp, dict):
                    continue
                game_name = (gp.get("game") or {}).get("name")
                rank = gp.get("rank_label") or gp.get("rank")
                if game_name and rank:
                    games.append(f"{game_name} ({rank})")
                elif game_name:
                    games.append(str(game_name))
            if games:
                extra["games"] = games

        avatar = profile.get("avatar")
        if isinstance(avatar, dict) and avatar.get("url"):
            media["avatar"] = str(avatar["url"])
        banner = profile.get("banner")
        if isinstance(banner, dict) and banner.get("url"):
            media["banner"] = str(banner["url"])

        return Result.taken(extra=extra, media=media)

    return generic_validate(
        url,
        process,
        show_url=show_url,
        headers={"Accept": "application/json"},
        follow_redirects=True,
    )
