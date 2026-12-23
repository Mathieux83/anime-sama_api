"""Audit tour 4, point 16: package-internal seams are not private.

Helpers shared between sibling modules (``safe_url`` used by six
modules, ``page_js_views`` by catalogue/season,
``validated_page_url`` by catalogue, ...) carried a leading
underscore, which reads as module-private. They now carry plain
names in the module that owns their concept; an underscore name is
private to its own module and no sibling imports one. The shared
names stay package-internal: none is exported from the package
root. See "Package-internal interface" in GLOSSARY.md.
"""

import ast
from pathlib import Path

import anime_sama_api
from anime_sama_api import link_resolver, season, site_http, utils

SHARED = {
    site_http: [
        "safe_url",
        "redact_urls",
        "host_key",
        "is_http_downgrade",
        "safe_netloc",
        "RedirectRefusedError",
    ],
    utils: ["bounded_int", "decoded_traversal", "atomic_write_bytes"],
    link_resolver: ["page_js_views", "bounded_field"],
    season: ["validated_page_url"],
}


def test_no_sibling_module_imports_an_underscore_name():
    root = Path(__file__).resolve().parents[1] / "anime_sama_api"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level > 0:
                offenders += [
                    f"{path.name}: {alias.name}"
                    for alias in node.names
                    if alias.name.startswith("_")
                ]
    assert offenders == []


def test_shared_helpers_dropped_the_underscore():
    for module, names in SHARED.items():
        for name in names:
            assert callable(getattr(module, name)), (module.__name__, name)
            assert not hasattr(module, f"_{name}"), (module.__name__, name)


def test_shared_helpers_are_not_public_api():
    for names in SHARED.values():
        for name in names:
            assert name not in anime_sama_api.__all__
