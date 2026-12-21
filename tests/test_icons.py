"""Icons in the theme color: recolored from the shipped ones, one file per color, the shipped one when that fails."""

import struct
from pathlib import Path

import pytest

from monkime.pime import icons, monkey
from monkime.pime.settings_ui import UI_DIR

SHIPPED = Path(__file__).resolve().parents[1] / "frontend" / "pime" / "monkime" / "chi.ico"


def pixels(ico, size):
    for n in range(struct.unpack_from("<H", ico, 4)[0]):
        start = struct.unpack_from("<I", ico, 6 + 16 * n + 12)[0]
        if ico[6 + 16 * n] == size:
            return [ico[start + 40 + i:start + 44 + i] for i in range(0, size * size * 4, 4)]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(icons, "_made", {})
    monkeypatch.setattr(icons, "_share", lambda folder: None)


def test_recolor_changes_the_color_and_nothing_else():
    old = SHIPPED.read_bytes()
    new = icons.recolor(old, {monkey.GREEN: "#db1f70", icons.WHITE: icons.WHITE})
    a, b = pixels(old, 32), pixels(new, 32)
    assert [p[3] for p in a] == [p[3] for p in b]
    assert bytes.fromhex("659127ff") in a and bytes.fromhex("659127ff") not in b and bytes.fromhex("701fdbff") in b
    assert [p == b"\xff" * 4 for p in a] == [p == b"\xff" * 4 for p in b]


def test_monkey_icon_keeps_the_sizes_windows_use():
    new = icons.monkey_icon((UI_DIR / "icon.ico").read_bytes(), "#db1f70")
    assert all(pixels(new, s) for s in (16, 32, 48))


def test_default_color_is_the_shipped_file(tmp_path):
    assert icons.mode_icon(str(SHIPPED), monkey.GREEN, tmp_path) == str(SHIPPED)
    assert not list(tmp_path.iterdir())


def test_one_file_per_color_and_few_are_kept(tmp_path):
    first = icons.mode_icon(str(SHIPPED), "#db1f70", tmp_path)
    assert "db1f70" in first and Path(first).exists() and icons.mode_icon(str(SHIPPED), "#db1f70", tmp_path) == first
    paths = {icons.mode_icon(str(SHIPPED), f"#8040{n}0", tmp_path) for n in range(8)}
    assert len(paths) == 8 and len(list(tmp_path.iterdir())) == icons.KEEP
    Path(first).unlink(missing_ok=True)
    assert Path(icons.mode_icon(str(SHIPPED), "#db1f70", tmp_path)).exists()  # deleted: made again


def test_falls_back_to_the_shipped_file(tmp_path, monkeypatch):
    def fail(folder):
        raise OSError("no permission")

    monkeypatch.setattr(icons, "_share", fail)  # sandboxed programs could not read it: they would show no icon at all
    assert icons.mode_icon(str(SHIPPED), "#db1f70", tmp_path) == str(SHIPPED)
    assert not list(tmp_path.glob("*.ico"))


@pytest.mark.parametrize("accent", ["#000000", "#ffffff", "#ffff00"])
def test_white_stays_readable_on_the_badge(accent):
    low, high = monkey.BADGE_L
    assert low - 0.01 <= monkey._to_oklch(monkey.badge(accent))[0] <= high + 0.01


def test_the_mode_icon_follows_the_setting(tmp_path, monkeypatch):
    """「中」 follows the setting, with another path for another color."""
    from monkime.pime.service import MonkimeService
    from monkime.pime.settings import Settings

    monkeypatch.setattr(icons, "icon_folder", lambda: tmp_path / "made")
    cfg = Settings()
    s = MonkimeService.__new__(MonkimeService)
    s.cfg, s.icon_dir, s.english = cfg, str(SHIPPED.parent), False
    assert s._mode_icon() == str(SHIPPED)
    cfg.accent_color = "#db1f70"
    assert "db1f70" in s._mode_icon()
