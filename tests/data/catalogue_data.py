"""Expected catalogues for the live tests, built on the resolved site.

The Anime-Sama domain moves over time and Catalogue equality compares
URLs, so the expected objects are built from the site URL resolved at
run time (see tests/conftest.py) instead of hard-coding a host.
"""

from typing import NamedTuple

from anime_sama_api.catalogue import Catalogue


class LiveCatalogues(NamedTuple):
    one_piece: Catalogue
    mha: Catalogue
    gumball: Catalogue


def build(site_url: str) -> LiveCatalogues:
    base = site_url if site_url.endswith("/") else site_url + "/"
    return LiveCatalogues(
        one_piece=Catalogue(f"{base}catalogue/one-piece/"),
        mha=Catalogue(f"{base}catalogue/my-hero-academia/"),
        gumball=Catalogue(f"{base}catalogue/le-monde-incroyable-de-gumball/"),
    )
