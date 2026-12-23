"""Declared page data parsed from inline scripts. No JavaScript execution."""

import json
import re
from dataclasses import dataclass, field
from typing import cast, get_args

from .js_views import LinkError, extract_bdd_script, js_views, page_js_views
from .langs import LangId
from .site_http import host_key

_MAX_PLAYERS = 64
_MAX_EPISODES_PER_PLAYER = 10_000
_MAX_DECLARED_LANGUAGES = 64


@dataclass
class PageData:
    token: str
    players: dict[int, list[str]]
    final_order: bool
    languages: tuple[LangId, ...] | None = None
    link_meta: dict[str, tuple[str, int | None]] = field(
        default_factory=dict, repr=False, compare=False
    )
    host_infos: dict[str, tuple[str | None, bool]] = field(
        default_factory=dict, repr=False, compare=False
    )


def _declared_languages(source: str, masked: str) -> tuple[LangId, ...] | None:
    """Known language ids declared by ``languesDispo``, or None.

    The declaration is located on the masked view (a decoy inside a
    string or comment is blanked there) and read from *source* at
    the same offsets, with the same bounds as the eps arrays: a
    JSON array literal only, commas counted on the masked view
    before decoding so a giant list is refused without being built,
    and only a statement terminator may follow it. Entries are
    filtered to the known language ids and deduplicated; unknown
    ids and wrong types are ignored. Absent, unreadable, oversized
    or empty of known ids returns None -- the declaration is
    optional metadata, so it never raises, unlike the eps arrays.
    """
    match = re.search(
        r"(?:\b(?:var|let|const)\s+|,\s*)languesDispo\s*=\s*",
        masked,
    )
    if match is None:
        return None
    start = match.end()
    while start < len(masked) and masked[start] in " \t\r\n":
        start += 1
    if start >= len(masked) or masked[start] != "[":
        return None
    depth = 0
    commas = 0
    closed = False
    for punct in re.compile(r"[,\[\]]").finditer(masked, start):
        char = punct.group()
        if char == ",":
            commas += 1
            if commas >= _MAX_DECLARED_LANGUAGES:
                return None
        elif char == "[":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                closed = True
                break
    if not closed:
        return None
    try:
        values, end = json.JSONDecoder().raw_decode(source, match.end())
    except (ValueError, RecursionError):
        return None
    rest = source[end:].lstrip(" \t\r")
    if rest and not rest.startswith((";", ",", "\n", "}")):
        return None
    if not isinstance(values, list):
        return None
    known = get_args(LangId)
    declared: list[LangId] = []
    for value in values:
        if isinstance(value, str) and value in known and value not in declared:
            declared.append(cast(LangId, value))
    return tuple(declared) or None


def _declared_object(
    source: str, masked: str, name: str, max_commas: int
) -> dict[str, object] | None:
    """JSON object declared as ``name = {...}``, or None.

    Same bounds as ``_declared_languages``: located on the masked
    view (decoys in strings/comments are blanked there), commas
    counted on the masked view before decoding so an oversized
    object is refused without being built, and only a statement
    terminator may follow it. Optional metadata never raises.
    """
    match = re.search(
        rf"(?:\b(?:var|let|const)\s+|,\s*){name}\s*=\s*",
        masked,
    )
    if match is None:
        return None
    start = match.end()
    while start < len(masked) and masked[start] in " \t\r\n":
        start += 1
    if start >= len(masked) or masked[start] != "{":
        return None
    depth = 0
    commas = 0
    closed = False
    for punct in re.compile(r"[,\[\]{}]").finditer(masked, start):
        char = punct.group()
        if char == ",":
            commas += 1
            if commas > max_commas:
                return None
        elif char in "[{":
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                closed = True
                break
    if not closed:
        return None
    try:
        values, end = json.JSONDecoder().raw_decode(source, match.end())
    except (ValueError, RecursionError):
        return None
    rest = source[end:].lstrip(" \t\r")
    if rest and not rest.startswith((";", ",", "\n", "}")):
        return None
    return values if isinstance(values, dict) else None


def _valid_declared_host(value: object) -> str | None:
    """Canonical host key for a declared bare hostname, or None."""
    if not isinstance(value, str) or not value or len(value) > 253:
        return None
    if any(char in value for char in "/@:?#[]\\ \t\r\n"):
        return None
    return host_key(f"//{value}")


def _eps_meta(
    source: str, masked: str, players: dict[int, list[str]]
) -> dict[str, tuple[str, int | None]]:
    """Validated ``epsMeta`` entries for the page's own link ids.

    Only ids the eps arrays actually reference are kept, so the
    result is bounded by the already-capped reference count; the
    comma cap (two per referenced id: one inside ``[host, state]``,
    one between entries, plus slack) refuses a hostile object
    before it is decoded. Entries with an invalid host, a state
    outside {1, 2} or any other shape are ignored, never fatal:
    a lying or unreadable declaration only loses the optimisation.
    """
    needed = {
        ref[5:] for refs in players.values() for ref in refs if ref.startswith("lien:")
    }
    if not needed:
        return {}
    declared = _declared_object(source, masked, "epsMeta", 2 * len(needed) + 64)
    if declared is None:
        return {}
    meta: dict[str, tuple[str, int | None]] = {}
    for link_id, entry in declared.items():
        if link_id not in needed or not isinstance(entry, list):
            continue
        if len(entry) not in (1, 2):
            continue
        host = _valid_declared_host(entry[0])
        if host is None:
            continue
        state = entry[1] if len(entry) == 2 else None
        if state is not None and (
            isinstance(state, bool) or not isinstance(state, int) or state not in (1, 2)
        ):
            continue
        meta[link_id] = (host, state)
    return meta


_MAX_HOST_INFOS = 512
_MAX_HOST_NAME_CHARS = 64


def _host_infos(source: str, masked: str) -> dict[str, tuple[str | None, bool]]:
    """Validated ``lecteursInfos`` entries: host -> (name, dead).

    Same bounds as ``_eps_meta``: the comma cap (six per entry at
    most: nom/pub/hd/mort plus separators) refuses a hostile
    object before decoding, and more than the entry cap is
    unreadable metadata. Invalid hosts and non-object entries are
    ignored; a name is kept only as bounded text, ``mort`` only
    as the JSON boolean true. ``pub``/``hd`` are not read.
    """
    declared = _declared_object(source, masked, "lecteursInfos", 6 * _MAX_HOST_INFOS)
    if declared is None or len(declared) > _MAX_HOST_INFOS:
        return {}
    infos: dict[str, tuple[str | None, bool]] = {}
    for raw_host, entry in declared.items():
        host = _valid_declared_host(raw_host)
        if host is None or not isinstance(entry, dict):
            continue
        name = entry.get("nom")
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > _MAX_HOST_NAME_CHARS
        ):
            name = None
        infos[host] = (name.strip() if name else None, entry.get("mort") is True)
    return infos


def parse_page(html: str) -> PageData:
    source, masked = js_views(extract_bdd_script(html))
    token_match = re.search(
        r"(?:\b(?:var|let|const)\s+|,\s*)epsJeton\s*=\s*([\"'])(.*?)\1",
        masked,
        re.DOTALL,
    )
    players: dict[int, list[str]] = {}
    decoder = json.JSONDecoder()
    declaration = re.compile(r"(?:\b(?:var|let|const)\s+|,\s*)eps(\d+)\s*=\s*")
    array_punct = re.compile(r"[,\[\]]")
    pos = 0
    while (match := declaration.search(masked, pos)) is not None:
        digits = match[1].lstrip("0")
        if len(digits) > 9:
            raise LinkError("Invalid episode array")
        player = int(digits or "0")
        if player not in players and len(players) >= _MAX_PLAYERS:
            raise LinkError(f"Too many players in page (limit {_MAX_PLAYERS})")
        start = match.end()
        while start < len(masked) and masked[start] in " \t\r\n":
            start += 1
        if start < len(masked) and masked[start] == "[":
            depth = 0
            commas = 0
            for punct in array_punct.finditer(masked, start):
                char = punct.group()
                if char == ",":
                    commas += 1
                    if commas >= _MAX_EPISODES_PER_PLAYER:
                        raise LinkError(
                            "Too many episodes for player "
                            f"{player} (limit {_MAX_EPISODES_PER_PLAYER})"
                        )
                elif char == "[":
                    depth += 1
                else:
                    depth -= 1
                    if depth == 0:
                        break
        try:
            values, end = decoder.raw_decode(source, match.end())
        except (ValueError, RecursionError) as exc:
            raise LinkError("Unsupported episode array syntax (expected JSON)") from exc
        rest = source[end:].lstrip(" \t\r")
        if rest and not rest.startswith((";", ",", "\n", "}")):
            raise LinkError("Unsupported episode array syntax (expected JSON)")
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise LinkError("Invalid episode array")
        players[player] = values
        pos = end
    if not players:
        raise LinkError(
            "No inline epsN arrays found; page unavailable or format changed"
        )
    needs_token = any(v.startswith("lien:") for a in players.values() for v in a)
    if needs_token and token_match is None:
        raise LinkError("epsJeton missing")
    token: str = (
        source[token_match.start(2) : token_match.end(2)]
        if token_match is not None
        else ""
    )
    final = bool(re.search(r"\bepsOrdreFinal\s*=\s*true\b", masked))
    page_source, page_masked = page_js_views(html)
    return PageData(
        token,
        players,
        final,
        _declared_languages(page_source, page_masked),
        _eps_meta(source, masked, players),
        _host_infos(page_source, page_masked),
    )
