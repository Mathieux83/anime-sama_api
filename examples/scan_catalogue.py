import asyncio

from anime_sama_api import AnimeSama, Catalogue, find_site_url


async def scan(catalogue: Catalogue, semaphore: asyncio.Semaphore) -> str:
    async with semaphore:
        return await catalogue.state()


async def async_main() -> None:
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


if __name__ == "__main__":
    asyncio.run(async_main())
