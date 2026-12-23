import asyncio
import re
from datetime import UTC, datetime
from email.utils import format_datetime
from html import escape
from zoneinfo import ZoneInfo

from anime_sama_api import AnimeSama, find_site_url

# Characters illegal in XML 1.0: C0 controls other than tab/LF/CR,
# lone surrogates and the non-characters U+FFFE/U+FFFF. escape() alone
# leaves them in, which makes the whole feed unparseable.
_XML_INVALID = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def xml_text(value: str) -> str:
    return escape(_XML_INVALID.sub("", value))


async def main() -> None:
    url = await find_site_url()

    if url is None:
        raise RuntimeError

    async with AnimeSama(url) as anime_sama:
        new_releases = await anime_sama.new_episodes()

    print(
        f'<rss version="2.0">\n<channel>\n'
        f"<title>{xml_text(url)} new episodes</title>\n"
        f"<link>{xml_text(url)}/</link>\n"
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
            f'<enclosure url="{xml_text(release.image_url)}" length="0" type="image/jpeg"/>\n'
            f"</item>"
        )

    print("\n</channel>\n</rss>")


if __name__ == "__main__":
    asyncio.run(main())
