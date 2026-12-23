import asyncio
import sys

from anime_sama_api import AnimeSama, Catalogue, find_site_url


async def scan(catalogue: Catalogue, semaphore: asyncio.Semaphore) -> str:
    async with semaphore:
        return await catalogue.state()


async def async_main() -> int:
    url = await find_site_url()

    if url is None:
        raise RuntimeError

    semaphore = asyncio.Semaphore(5)
    async with AnimeSama(url) as anime_sama:
        catalogues = await anime_sama.all_catalogues()
        results = await asyncio.gather(
            *(scan(catalogue, semaphore) for catalogue in catalogues),
            return_exceptions=True,
        )
    print(results)
    # Per-catalogue failures are isolated above, but the caller must
    # still be able to tell a partial scan from a complete one.
    return int(any(isinstance(result, BaseException) for result in results))


if __name__ == "__main__":
    sys.exit(asyncio.run(async_main()))
