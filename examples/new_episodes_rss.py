import asyncio
import re
from datetime import UTC, datetime
from email.utils import format_datetime
from html import escape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from anime_sama_api import AnimeSama, find_site_url

# Characters illegal in XML 1.0: C0 controls other than tab/LF/CR,
# lone surrogates and the non-characters U+FFFE/U+FFFF. escape() alone
# leaves them in, which makes the whole feed unparseable.
_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def xml_text(value: str) -> str:
    return escape(_XML_INVALID.sub("", value))


def enclosure(image_url: str) -> str:
    # Only a non-empty absolute http(s) URL is a usable enclosure;
    # anything else (empty, relative, another scheme) is omitted
    # rather than emitted for feed readers to choke on.
    url = _XML_INVALID.sub("", image_url).strip()
    if any(char.isspace() for char in url):
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return ""
    # The byte length is unknown here: omit it rather than fabricate
    # length="0"; the type comes from the extension, or is omitted.
    suffix = parts.path.rsplit("/", 1)[-1].rpartition(".")[2].lower()
    mime = {
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "png": "image/png",
        "webp": "image/webp",
    }.get(suffix)
    type_attr = f' type="{mime}"' if mime else ""
    return f'<enclosure url="{xml_text(url)}"{type_attr}/>\n'


async def main() -> None:
    url = await find_site_url()

    if url is None:
        raise RuntimeError

    async with AnimeSama(url) as anime_sama:
        new_releases = await anime_sama.new_episodes()

    print(
        f'<rss version="2.0">\n<channel>\n'
        f"<title>{xml_text(url)} new episodes</title>\n"
        # find_site_url() already ends with "/": keep exactly one.
        f"<link>{xml_text(url.rstrip('/'))}/</link>\n"
        f"<lastBuildDate>{format_datetime(datetime.now(UTC))}</lastBuildDate>\n"
    )

    for release in reversed(new_releases):
        # release.timestamp is a naive Europe/Paris wall-clock time.
        pub_date = format_datetime(
            release.timestamp.replace(tzinfo=ZoneInfo("Europe/Paris"))
        )
        guid = f"{release.page_url}#{release.language}#{release.episode_name}"
        print(
            f"<item>\n"
            f"<title>New release for {xml_text(release.series_name)}</title>\n"
            f"<description>{xml_text(release.fancy_name)}</description>\n"
            f"<link>{xml_text(release.page_url)}</link>\n"
            f'<guid isPermaLink="false">{xml_text(guid)}</guid>\n'
            f"<pubDate>{pub_date}</pubDate>\n"
            f"{enclosure(release.image_url)}"
            f"</item>"
        )

    print("\n</channel>\n</rss>")


if __name__ == "__main__":
    asyncio.run(main())
