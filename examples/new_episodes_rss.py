import asyncio
from datetime import UTC, datetime
from email.utils import format_datetime
from html import escape
from zoneinfo import ZoneInfo

from anime_sama_api import AnimeSama, find_site_url


async def main() -> None:
    url = await find_site_url()

    if url is None:
        raise RuntimeError

    async with AnimeSama(url) as anime_sama:
        new_releases = await anime_sama.new_episodes()

    print(
        f'<rss version="2.0">\n<channel>\n'
        f"<title>{escape(url)} new episodes</title>\n"
        f"<link>{escape(url)}/</link>\n"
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
            f"<title>New release for {escape(release.series_name)}</title>\n"
            f"<description>{escape(release.fancy_name)}</description>\n"
            f"<link>{escape(release.page_url)}</link>\n"
            f'<guid isPermaLink="false">{escape(guid)}</guid>\n'
            f"<pubDate>{pub_date}</pubDate>\n"
            f'<enclosure url="{escape(release.image_url)}" length="0" type="image/jpeg"/>\n'
            f"</item>"
        )

    print("\n</channel>\n</rss>")


if __name__ == "__main__":
    asyncio.run(main())
