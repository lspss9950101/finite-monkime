"""The monkey in the theme color: the default stays as drawn, and every color leaves the parts apart."""

import re

import pytest

from monkime.pime import monkey
from monkime.pime.settings_ui import UI_DIR, build_html

LOGO = (UI_DIR / "logo.svg").read_text(encoding="utf-8")


def lightness(color):
    return monkey._to_oklch(color)[0]


def test_default_color_is_the_original_drawing():
    assert monkey.palette("#279165") == monkey.SHADES
    for color in monkey.SHADES.values():  # and the conversion there and back changes nothing
        assert monkey._to_hex(*monkey._to_oklch(color)) == color


@pytest.mark.parametrize("accent", ["#000000", "#ffffff", "#ffff00", "#0000ff", "#ff0000", "#00ff00", "#808080", "#db1f70", "#986f0b"])
def test_parts_stay_apart(accent):
    p = monkey.palette(accent)
    assert set(p) == set(monkey.SHADES) and all(re.fullmatch(r"#[0-9a-f]{6}", c) for c in p.values())
    face = lightness(p["face"])
    assert lightness(p["light"]) - face > 0.15
    assert face - lightness(p["hat"]) > 0.1 and face - lightness(p["ink"]) > 0.1


def test_page_has_the_drawing_with_variables():
    html = build_html()
    assert 'src="logo.svg"' not in html
    for name, color in monkey.SHADES.items():
        assert color in LOGO and f"var(--monkey-{name},{color})" in html
    assert 'fill="#d2b35c"' in html  # the gold stays


def test_colored_drawing_for_the_dock():
    """The Mac Dock icon: the colors written in, since an image has no CSS variables."""
    assert monkey.colored_svg(LOGO, monkey.GREEN) == LOGO
    p = monkey.palette("#db1f70")
    svg = monkey.colored_svg(LOGO, "#db1f70")
    assert all(c not in svg for c in monkey.SHADES.values()) and all(c in svg for c in p.values())
    assert 'fill="#d2b35c"' in svg and "var(" not in svg
