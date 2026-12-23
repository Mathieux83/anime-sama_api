"""Revue 1 point 5: JS comments/comma declarations and template fields.

parse_page rejected a comment after an epsN array and a comma
declaration (``var eps1 = [...], eps2 = [...];``), both valid JS.
The episode_path template validation accepted attribute/index access
(``{series.__class__}``, ``{series[0]}``), which str.format happily
resolves against the substituted strings.
"""

import json
from pathlib import Path

import pytest

from anime_sama_api.cli import config as config_module
from anime_sama_api.link_resolver import LinkError, parse_page


def _html(script: str) -> str:
    return f'<script data-source="bdd">{script}</script>'


@pytest.mark.parametrize(
    "script",
    [
        'var eps1 = ["https://example.test/v"] /* lecteur principal */;',
        'var eps1 = ["https://example.test/v"] // lecteur principal\n',
        'var eps1 = ["https://example.test/v"]; /* var eps1 = ["evil"]; */',
        (
            'var eps1 = /* avant */ ["https://example.test/v", // milieu\n'
            ' "https://example.test/w"];'
        ),
    ],
)
def test_eps_array_with_js_comment(script: str) -> None:
    players = parse_page(_html(script)).players
    assert players[1][0] == "https://example.test/v"
    assert all("evil" not in url for urls in players.values() for url in urls)


@pytest.mark.parametrize(
    "script",
    [
        'var eps1 = ["https://example.test/v"], eps2 = ["https://example.test/w"];',
        'let eps1 = ["https://example.test/v"],\n eps2 = ["https://example.test/w"];',
        (
            'const eps1 = ["https://example.test/v"] /* c */,'
            ' eps2 = ["https://example.test/w"];'
        ),
    ],
)
def test_eps_comma_declaration(script: str) -> None:
    assert parse_page(_html(script)).players == {
        1: ["https://example.test/v"],
        2: ["https://example.test/w"],
    }


def test_eps_comma_declaration_with_jeton() -> None:
    data = parse_page(_html('var eps1 = ["lien:11"], epsJeton = "tok";'))
    assert data.players == {1: ["lien:11"]}
    assert data.token == "tok"


@pytest.mark.parametrize(
    "script",
    [
        'var eps1 = ["https://example.test/v"] /* c */.concat(["x"]);',
        'var eps1 = ["https://example.test/v"] /* jamais ferme;',
        'var eps1 = ["https://example.test/v"], eps2 = ["x"].concat(["y"]);',
    ],
)
def test_eps_unsupported_syntax_still_raises(script: str) -> None:
    with pytest.raises(LinkError):
        parse_page(_html(script))


def _write_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
) -> None:
    system_dir = tmp_path / "system-config"
    system_dir.mkdir(parents=True, exist_ok=True)
    (system_dir / "config.toml").write_bytes(
        f"episode_path = {json.dumps(episode_path)}\n".encode()
    )
    monkeypatch.setattr(
        config_module, "user_config_dir", lambda *args, **kwargs: str(system_dir)
    )
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    "episode_path",
    [
        "{series.__class__}/{episode}",
        "{series[0]}/{episode}",
        "{season.__class__.__mro__}/{episode}",
        "{episode[0]}",
        "{series}/{episode.__len__}",
    ],
)
def test_config_rejects_attribute_or_index_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, episode_path: str
) -> None:
    _write_config(tmp_path, monkeypatch, episode_path)

    with pytest.raises(config_module.ConfigError, match=r"episode_path"):
        config_module.load_config()
