from typing import Literal

# Display languages shown to users (e.g. "VOSTFR", "VF").
Lang = Literal["VASTFR", "VCN", "VF", "VJSTFR", "VKR", "VQC", "VOSTFR"]
# Language IDs used in Anime-Sama URLs and page paths (e.g. "vostfr").
LangId = Literal["va", "vcn", "vf", "vf1", "vf2", "vj", "vkr", "vqc", "vostfr"]
FlagId = Literal["cn", "qc", "en", "pal", "kr", "fr", "jp"]

# Each display language mapped to the site language IDs that serve it.
lang2ids: dict[Lang, list[LangId]] = {
    "VOSTFR": ["vostfr"],
    "VASTFR": ["va"],
    "VCN": ["vcn"],
    "VF": ["vf", "vf1", "vf2"],
    "VJSTFR": ["vj"],
    "VKR": ["vkr"],
    "VQC": ["vqc"],
}

# Inverse of ``lang2ids``: each site language ID mapped to its language.
id2lang: dict[LangId, Lang] = {
    lang_id: lang for lang, langs_id in lang2ids.items() for lang_id in langs_id
}

# Flag emoji per language (keyed by both ``Lang`` and ``LangId``).
flags: dict[Lang | LangId, str] = {
    "VOSTFR": "",
    "VASTFR": "🇬🇧",
    "VCN": "🇨🇳",
    "VF": "🇫🇷",
    "VJSTFR": "🇯🇵",
    "VKR": "🇰🇷",
    "VQC": "🏴󠁣󠁡󠁱󠁣󠁿",
}

flagid2lang: dict[FlagId, Lang] = {
    "cn": "VCN",
    "qc": "VQC",
    "en": "VASTFR",
    "kr": "VKR",
    "fr": "VF",
    "jp": "VJSTFR",
}

for language, language_ids in lang2ids.items():
    for lang_id in language_ids:
        flags[lang_id] = flags[language]


if __name__ == "__main__":
    import asyncio
    import re
    from pprint import pprint

    import httpx

    from anime_sama_api.top_level import AnimeSama

    SCRIPT_VIDEO_URL = "https://anime-sama.si/js/contenu/script_videos.js"
    page = httpx.get(SCRIPT_VIDEO_URL).text
    langs = {}

    matches = re.findall(r"if\((.+)\){langue = \"(.+)\";}", page)
    for match in matches:
        langs[match[1]] = match[0].split('"')[1::2]

    pprint(langs)

    async def main() -> None:
        async for catalogue in AnimeSama("https://anime-sama.to/").catalogues_iter():
            if await catalogue.seasons():
                break
        else:
            raise RuntimeError

        vostfr_url = (await catalogue.seasons())[0].url + "vostfr/"
        response = await catalogue.client.get(vostfr_url)
        response.raise_for_status()
        print(set(re.findall(r"src=\".+flag_(.+?)\.png\"", response.text)))

    asyncio.run(main())
