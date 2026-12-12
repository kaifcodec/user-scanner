import html
import re
from urllib.parse import quote

from user_scanner.core.impersonate import impersonate_validate
from user_scanner.core.result import Result


def validate_discogs(user: str) -> Result:
    encoded_user = quote(user, safe="")
    url = f"https://www.discogs.com/user/{encoded_user}"

    def process(response) -> Result:
        if (
            response.status_code == 404
            and "<h1>404! Oh no!</h1>" in response.text
            and "We couldn't find that page." in response.text
        ):
            return Result.available()

        if response.status_code != 200:
            return Result.error(f"Unexpected response status: {response.status_code}")

        heading = re.search(
            r'<h1>\s*<a[^>]+href="/user/([^"]+)"[^>]*>(.*?)</a>\s*</h1>',
            response.text,
            re.IGNORECASE | re.DOTALL,
        )
        if not heading:
            return Result.error("Could not verify Discogs profile response")

        page_user = html.unescape(re.sub(r"<[^>]+>", "", heading.group(2))).strip()
        if page_user.casefold() != user.casefold():
            return Result.error("Profile response did not match the requested username")

        extra: dict[str, str] = {}
        media: dict[str, str] = {}

        if real_name := re.search(
            r'class="profile_username(?![^"]*no_real_name)[^"]*"[^>]*>.*?<h2[^>]*>(.*?)</h2>',
            response.text,
            re.IGNORECASE | re.DOTALL,
        ):
            cleaned_name = " ".join(
                html.unescape(re.sub(r"<[^>]+>", " ", real_name.group(1))).split()
            )
            if cleaned_name:
                extra["name"] = cleaned_name

        if bio_block := re.search(
            r'<ul class="list_no_style profile_bio">(.*?)</ul>',
            response.text,
            re.IGNORECASE | re.DOTALL,
        ):
            for item in re.findall(r"<li[^>]*>(.*?)</li>", bio_block.group(1), re.DOTALL):
                link = re.search(r'<a[^>]+href="([^"]+)"', item, re.IGNORECASE)
                text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", item)).split())
                if not text:
                    continue
                if text.startswith("Joined on "):
                    extra["joined"] = text.removeprefix("Joined on ").strip()
                elif link:
                    extra["website"] = html.unescape(link.group(1)).strip()
                elif "location" not in extra:
                    extra["location"] = text

        if profile_sections := re.search(
            r'<ul[^>]*class="profile_sections[^"]*"[^>]*>(.*?)</ul>',
            response.text,
            re.IGNORECASE | re.DOTALL,
        ):
            for label, count in re.findall(
                r'<a[^>]+href="/user/[^"]+"[^>]*>\s*([^<]+?)\s*<small[^>]*class="facet_count[^"]*"[^>]*>\s*([^<]+?)\s*</small>',
                profile_sections.group(1),
                re.IGNORECASE | re.DOTALL,
            ):
                key = label.strip().lower().replace(" ", "_")
                if key and count.strip():
                    extra[key] = count.strip()

        for section_match in re.finditer(
            r'<li class="no_link">\s*([^<]+?)\s*<small class="facet_count">\s*([^<]+?)\s*</small>\s*</li>',
            response.text,
            re.IGNORECASE | re.DOTALL,
        ):
            key = section_match.group(1).strip().lower().replace(" ", "_")
            val = section_match.group(2).strip()
            if key and val:
                extra[key] = val

        if avatar := re.search(
            r'class="user_avatar[^"]*"[^>]+data-large-avatar="([^"]+)"',
            response.text,
        ):
            media["avatar"] = html.unescape(avatar.group(1)).strip()

        return Result.taken(extra=extra, media=media)

    return impersonate_validate(url, process, show_url=url, allow_redirects=True)
