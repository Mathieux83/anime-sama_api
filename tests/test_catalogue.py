import pytest

pytest_plugins = ("pytest_asyncio",)
pytestmark = pytest.mark.live


@pytest.mark.asyncio
async def test_seasons(live_catalogues, live_seasons):
    assert live_seasons.one_piece == await live_catalogues.one_piece.seasons()
    assert live_seasons.mha == await live_catalogues.mha.seasons()
    assert live_seasons.gumball == await live_catalogues.gumball.seasons()


@pytest.mark.asyncio
async def test_avancement(live_catalogues):
    assert (
        await live_catalogues.one_piece.news()
        == "Un remake de One Piece est prévu le 4 février 2027."
    )
    assert await live_catalogues.gumball.news() == ""
    assert await live_catalogues.mha.news() == ""


@pytest.mark.asyncio
async def test_correspondence(live_catalogues):
    assert (
        await live_catalogues.one_piece.correspondence()
        == "Episode 1155 -> Chapitre 1125"
    )
    assert await live_catalogues.gumball.correspondence() == ""
    assert (
        await live_catalogues.mha.correspondence()
        == "Saison 8 Épisode 2 -> Chapitre 403"
    )


@pytest.mark.asyncio
async def test_state(live_catalogues):
    assert await live_catalogues.one_piece.state() == "En cours"
    assert await live_catalogues.gumball.state() == ""
    assert await live_catalogues.mha.state() == "Terminé"


@pytest.mark.asyncio
async def test_year(live_catalogues):
    assert await live_catalogues.one_piece.year() == 1999
    assert await live_catalogues.gumball.year() == 2011
    assert await live_catalogues.mha.year() == 2016


@pytest.mark.asyncio
async def test_episode_count(live_catalogues):
    assert await live_catalogues.one_piece.episode_count() == 1180
    assert await live_catalogues.gumball.episode_count() == 240
    assert await live_catalogues.mha.episode_count() == 170


@pytest.mark.asyncio
async def test_creator(live_catalogues):
    assert await live_catalogues.one_piece.creator() == "Eiichirou Oda"
    assert await live_catalogues.gumball.creator() == ""
    assert await live_catalogues.mha.creator() == "Kouhei Horikoshi"


@pytest.mark.asyncio
async def test_studio(live_catalogues):
    assert await live_catalogues.one_piece.studio() == "Toei Animation"
    assert await live_catalogues.gumball.studio() == ""
    assert await live_catalogues.mha.studio() == "bones"


@pytest.mark.asyncio
async def test_synopsis(live_catalogues):
    assert (
        await live_catalogues.one_piece.synopsis()
        == """Il fut un temps où Gold Roger était le plus grand de tous les pirates, le "Roi des Pirates" était son surnom. A sa mort, son trésor d'une valeur inestimable connu sous le nom de "One Piece" fut caché quelque part sur "Grand Line". De nombreux pirates sont partis à la recherche de ce trésor mais tous sont morts avant même de l'atteindre. Monkey D. Luffy rêve de retrouver ce trésor légendaire et de devenir le nouveau "Roi des Pirates". Après avoir mangé un fruit du démon, il possède un pouvoir lui permettant de réaliser son rêve. Il lui faut maintenant trouver un équipage pour partir à l'aventure !"""
    )
    assert (
        await live_catalogues.gumball.synopsis()
        == """Le quotidien de Gumball, un chaton bleu âgé 12 ans, ainsi que son compagnon Darwin, un poisson rouge domestique, devenu son frère adoptif après que des bras et des jambes lui aient poussé. Gumball et sa famille vivent à Elmore, une ville imaginaire, semblant appartenir au monde réel, mais qui est habitée par toutes sortes de créatures animées."""
    )
    assert (
        await live_catalogues.mha.synopsis()
        == """Dans un futur proche suite à une mutation génétique, 80% de la population mondiale possède des super pouvoirs appelés "Alters". Les super-héros protègent la population mondiale face aux super-vilains qui utilisent leur Alter à des fins maléfiques. Le plus célèbre des super-héro se nomme All Might. Izuku Midoriya en est fan, et rêve d'intégrer la filière super-héroïque du lycée Yuei pour suivre les traces de son idole ainsi devenir le plus grand des super-héros. Malheureusement, Izuku ne possède pas de pouvoir."""
    )
