import pytest

pytest_plugins = ("pytest_asyncio",)
pytestmark = pytest.mark.live


@pytest.mark.asyncio(loop_scope="session")
async def test_search(anime_sama, live_catalogues):
    assert live_catalogues.one_piece in await anime_sama.search("one piece")
    assert live_catalogues.mha in await anime_sama.search("mha")
    assert live_catalogues.gumball in await anime_sama.search("gumball")


@pytest.mark.asyncio(loop_scope="session")
async def test_all_catalogues(anime_sama, live_catalogues):
    async for catalogue in anime_sama.catalogues_iter():
        if live_catalogues.gumball == catalogue:
            break
    else:
        assert False
