"""The monkey in the user's theme color.

The drawing (ui/logo.svg, scripts/make_icons.py) uses six shades of the default green. Each keeps its distance from the face in OKLCH
(lightness, chroma, hue) when the face takes another color, so the default color gives back exactly the original drawing. The gold on
the cap stays gold.
"""

import math
import re

GREEN = "#279165"  # the face; also the default theme color
SHADES = {"face": GREEN, "ear": "#1d7550", "light": "#e3f4ea", "ink": "#123a2a", "hat": "#183f2e", "hat-hi": "#225a41"}
FACE_L = (0.50, 0.74)  # the face stays between the cap and eyes (dark) and the light parts, whatever color is picked
BADGE_L = (0.42, 0.64)  # the taskbar's 「中」: white on the color, on a dark or light taskbar
CHROMA_MAX = 1.6  # the other shades follow the face's vividness only this far


def _to_oklch(color: str) -> tuple[float, float, float]:
    v = int(color[1:], 16)
    r, g, b = ((c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) for c in ((v >> s & 0xFF) / 255 for s in (16, 8, 0)))
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)  # noqa: E741
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    a = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s
    b = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s
    return 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s, math.hypot(a, b), math.atan2(b, a)


def _to_hex(lightness: float, chroma: float, hue: float) -> str:
    while True:
        a, b = chroma * math.cos(hue), chroma * math.sin(hue)
        l = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3  # noqa: E741
        m = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
        s = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
        rgb = (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
               -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)
        if chroma < 0.002 or all(-0.001 <= c <= 1.001 for c in rgb):
            break
        chroma *= 0.97  # not a color the screen has: less vivid, same lightness and hue
    out = (min(1.0, max(0.0, c)) for c in rgb)
    return "#" + "".join(f"{round((c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055) * 255):02x}" for c in out)


def palette(accent: str) -> dict[str, str]:
    """The six shades for a theme color ("#rrggbb")."""
    if accent.lower() == GREEN:
        return dict(SHADES)
    l0, c0, h0 = _to_oklch(GREEN)
    l1, c1, h1 = _to_oklch(accent)
    l1 = min(FACE_L[1], max(FACE_L[0], l1))
    out = {"face": _to_hex(l1, c1, h1)}
    for name, shade in SHADES.items():
        if name != "face":
            lightness, chroma, hue = _to_oklch(shade)
            if name == "ear":  # next to the face: a step darker than it. The others are always light or always dark
                lightness += l1 - l0
            out[name] = _to_hex(lightness, chroma * min(CHROMA_MAX, c1 / c0), hue + h1 - h0)
    return out


def badge(accent: str) -> str:
    """The background of the taskbar's 「中」 for a theme color."""
    lightness, chroma, hue = _to_oklch(accent)
    if BADGE_L[0] <= lightness <= BADGE_L[1]:
        return accent.lower()
    return _to_hex(min(BADGE_L[1], max(BADGE_L[0], lightness)), chroma, hue)


def themed_svg(svg: str) -> str:
    """The drawing with its shades as CSS variables (--monkey-face…), for a page that sets them; the original color where it does not."""
    names = {color: name for name, color in SHADES.items()}
    return re.sub(r'\b(fill|stroke)="(#[0-9a-f]{6})"',
                  lambda m: f'style="{m[1]}:var(--monkey-{names[m[2]]},{m[2]})"' if m[2] in names else m[0], svg)


def colored_svg(svg: str, accent: str) -> str:
    """The drawing in the shades of a theme color, written in (for an image, where CSS variables do not reach)."""
    shades, names = palette(accent), {color: name for name, color in SHADES.items()}
    return re.sub(r'\b(fill|stroke)="(#[0-9a-f]{6})"', lambda m: f'{m[1]}="{shades[names[m[2]]]}"' if m[2] in names else m[0], svg)
