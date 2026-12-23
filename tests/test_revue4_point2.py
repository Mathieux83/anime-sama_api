"""Revue 4 point 2: season URL adoption committed before parsing.

Two languages redirected to another series whose pages carry no
usable bdd data raised ``EpisodeDataUnavailableError`` -- a failed
batch -- yet the other series URL had already been adopted,
breaking the "a failed batch adopts nothing" contract. Adoption now
runs only after parsing, and only usable (successfully parsed)
pages vote: an unusable redirected page cannot move the season,
alone or by completing another language's concordance. Legitimate
adoption from usable pages is preserved.
"""

import json

import httpx
import pytest

from anime_sama_api.season import EpisodeDataUnavailableError, Season

SEASON_URL = "https://example.test/catalogue/alpha/saison1/"
OTHER_URL = "https://example.test/catalogue/other/saison9/"
NEW_SEASON_URL = "https://new.example.test/catalogue/alpha/saison1/"
UNUSABLE = "<html><body>no episode data here</body></html>"


def make_html(ref: str) -> str:
    declarations = [
        f"var eps1 = {json.dumps([ref])};",
        'var epsJeton = "fixture-token";',
        "var epsOrdreFinal = true;",
    ]
    return (
        '<script data-source="bdd">'
        + "".join(declarations)
        + "</script>"
        + "<script>resetListe();\n\tfinirListe(1);\n}</script>"
    )


def redirect(location: str) -> httpx.Response:
    return httpx.Response(302, headers={"Location": location})


@pytest.mark.asyncio
async def test_unusable_redirected_pages_adopt_nothing_on_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in (SEASON_URL + "vf/", SEASON_URL + "vostfr/"):
            return redirect(OTHER_URL + url.removeprefix(SEASON_URL))
        if url in (OTHER_URL + "vf/", OTHER_URL + "vostfr/"):
            return httpx.Response(200, text=UNUSABLE)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        with pytest.raises(
            EpisodeDataUnavailableError, match="No page with usable bdd data"
        ):
            await season.episodes()

    # A failed batch adopts nothing: the season still points at the
    # original series, not at the redirected one.
    assert season.url == SEASON_URL
    assert season.site_url == "https://example.test/"


@pytest.mark.asyncio
async def test_unusable_page_does_not_complete_concordance():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "va/":
            return httpx.Response(200, text=make_html("lien:201"))
        if url in (SEASON_URL + "vf/", SEASON_URL + "vostfr/"):
            return redirect(OTHER_URL + url.removeprefix(SEASON_URL))
        if url == OTHER_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:901"))
        if url == OTHER_URL + "vostfr/":
            return httpx.Response(200, text=UNUSABLE)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        episodes = await season.episodes()

    # Only one usable page votes for the path change; the unusable
    # redirected page cannot supply the second concordant vote.
    assert season.url == SEASON_URL
    assert season.site_url == "https://example.test/"
    assert set(episodes[0].languages) == {"va", "vf"}


@pytest.mark.asyncio
async def test_legitimate_adoption_from_usable_pages_is_preserved():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url in (SEASON_URL + "vf/", SEASON_URL + "vostfr/"):
            return redirect(OTHER_URL + url.removeprefix(SEASON_URL))
        if url in (OTHER_URL + "vf/", OTHER_URL + "vostfr/"):
            return httpx.Response(200, text=make_html("lien:901"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        episodes = await season.episodes()

    # Two usable languages agreeing on the new parent path is a real
    # move, still adopted after the batch.
    assert season.url == OTHER_URL
    assert set(episodes[0].languages) == {"vf", "vostfr"}


@pytest.mark.asyncio
async def test_legitimate_origin_change_from_usable_page_is_preserved():
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == SEASON_URL + "vostfr/":
            return redirect(NEW_SEASON_URL + "vostfr/")
        if url == NEW_SEASON_URL + "vostfr/":
            return httpx.Response(200, text=make_html("lien:101"))
        if url == SEASON_URL + "vf/":
            return httpx.Response(200, text=make_html("lien:301"))
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        season = Season(SEASON_URL, client=client)
        await season.episodes()

    assert season.url == NEW_SEASON_URL
    assert season.site_url == "https://new.example.test/"
