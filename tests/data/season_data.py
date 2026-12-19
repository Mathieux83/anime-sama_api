"""Expected season lists for the live tests, built on the resolved site.

The Anime-Sama domain moves over time and Season equality compares
URLs, so the expected objects are built from the site URL resolved at
run time (see tests/conftest.py) instead of hard-coding a host. Only
the host is dynamic; the season paths are the live expectations.
"""

from typing import NamedTuple

from anime_sama_api.season import Season


class LiveSeasons(NamedTuple):
    one_piece: list[Season]
    gumball: list[Season]
    mha: list[Season]


def build(site_url: str) -> LiveSeasons:
    base = site_url if site_url.endswith("/") else site_url + "/"
    return LiveSeasons(
        one_piece=(
            [Season(f"{base}catalogue/one-piece/saison{i}/") for i in range(1, 13)]
            + [
                Season(f"{base}catalogue/one-piece/film/"),
                Season(f"{base}catalogue/one-piece/oav/"),
                Season(f"{base}catalogue/one-piece/saison1hs/"),
                Season(f"{base}catalogue/one-piece/saison2hs/"),
                Season(f"{base}catalogue/one-piece/kai/"),
            ]
            + [Season(f"{base}catalogue/one-piece/kai{i}/") for i in range(2, 12)]
        ),
        gumball=[
            Season(f"{base}catalogue/le-monde-incroyable-de-gumball/saison{i}/")
            for i in range(1, 7)
        ]
        + [
            Season(f"{base}catalogue/le-monde-incroyable-de-gumball/saison1hs/"),
            Season(f"{base}catalogue/le-monde-incroyable-de-gumball/saison2hs/"),
        ],
        mha=[
            Season(f"{base}catalogue/my-hero-academia/saison{i}/") for i in range(1, 9)
        ]
        + [
            Season(f"{base}catalogue/my-hero-academia/film/"),
        ],
    )
