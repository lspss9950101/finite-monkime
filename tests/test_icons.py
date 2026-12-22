"""Icons in the theme color: recolored from the shipped ones, one file per color, the shipped one when that fails."""

import struct
import zlib
from pathlib import Path

import pytest

from monkime.pime import icons, monkey
from test_pime import engine  # noqa: F401
from monkime.pime.settings_ui import UI_DIR

SHIPPED = Path(__file__).resolve().parents[1] / "frontend" / "pime" / "monkime" / "chi.ico"


def pixels(ico, size):
    for n in range(struct.unpack_from("<H", ico, 4)[0]):
        start = struct.unpack_from("<I", ico, 6 + 16 * n + 12)[0]
        if ico[6 + 16 * n] == size:
            return [ico[start + 40 + i:start + 44 + i] for i in range(0, size * size * 4, 4)]


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(icons, "icon_folder", lambda: tmp_path / "icons")  # never the real folder
    monkeypatch.setattr(icons, "_made", {})
    monkeypatch.setattr(icons, "_shared", set())
    monkeypatch.setattr(icons, "_followed", None)
    monkeypatch.setattr(icons, "_share", lambda folder: None)


def test_recolor_changes_the_color_and_nothing_else():
    old = SHIPPED.read_bytes()
    new = icons.recolor(old, {monkey.GREEN: "#db1f70", icons.WHITE: icons.WHITE})
    a, b = pixels(old, 32), pixels(new, 32)
    assert [p[3] for p in a] == [p[3] for p in b]
    assert bytes.fromhex("659127ff") in a and bytes.fromhex("659127ff") not in b and bytes.fromhex("701fdbff") in b
    assert [p == b"\xff" * 4 for p in a] == [p == b"\xff" * 4 for p in b]


def test_new_version_icons_are_shipped_and_keep_their_dot(tmp_path):
    for name in ("chi", "eng-light", "eng-dark"):
        assert (SHIPPED.parent / f"{name}-new.ico").is_file()
    dot = bytes.fromhex("1d6bf2ff")  # NEW, as BGRA
    shipped = SHIPPED.parent / "chi-new.ico"
    assert dot in pixels(shipped.read_bytes(), 32)
    made = Path(icons.mode_icon(str(shipped), "#0f6cbd", tmp_path))
    assert made != shipped and made.name != Path(icons.mode_icon(str(SHIPPED), "#0f6cbd", tmp_path)).name
    after = pixels(made.read_bytes(), 32)
    assert dot in after and bytes.fromhex("659127ff") not in after


def test_monkey_icon_keeps_the_sizes_windows_use():
    new = icons.monkey_icon((UI_DIR / "icon.ico").read_bytes(), "#db1f70")
    assert all(pixels(new, s) for s in (16, 32, 48))


def test_default_color_is_a_copy_named_by_its_drawing(tmp_path):
    """The DLL keeps icons by path while a program runs: an update that redraws one must give it another name."""
    green = Path(icons.mode_icon(str(SHIPPED), monkey.GREEN, tmp_path))
    assert green.parent == tmp_path and green.read_bytes() == SHIPPED.read_bytes()
    assert green.name == f"chi-{zlib.crc32(SHIPPED.read_bytes()):08x}.ico"
    eng = SHIPPED.parent / "eng-dark.ico"
    assert Path(icons.mode_icon(str(eng), folder=tmp_path)).name.startswith("eng-dark-")
    redrawn = tmp_path / "shipped" / "eng-dark.ico"
    redrawn.parent.mkdir()
    redrawn.write_bytes(eng.read_bytes() + b"\0")
    assert icons.mode_icon(str(redrawn), folder=tmp_path) != icons.mode_icon(str(eng), folder=tmp_path)


def test_missing_shipped_icon_is_used_as_it_is(tmp_path):
    missing = str(tmp_path / "eng-light.ico")
    assert icons.mode_icon(missing, folder=tmp_path / "made") == missing and not (tmp_path / "made").exists()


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
    s.cfg, s.icon_dir, s.english, s._badge = cfg, str(SHIPPED.parent), False, False
    assert Path(s._mode_icon()).read_bytes() == SHIPPED.read_bytes()  # green: the shipped drawing, under its checksum's name
    cfg.accent_color = "#db1f70"
    assert "db1f70" in s._mode_icon()


def test_chi_txt_says_which_icon_is_current(tmp_path):
    """The DLL follows it every second in every program: a new color shows without waiting for a key."""
    folder = tmp_path / "made"
    icons.publish(str(SHIPPED), monkey.GREEN, folder)
    pointer = folder / "chi.txt"
    assert icons.followed() == str(pointer) and Path(pointer.read_text(encoding="utf-8")).read_bytes() == SHIPPED.read_bytes()
    icons.publish(str(SHIPPED), "#db1f70", folder)
    made = pointer.read_text(encoding="utf-8")
    assert "db1f70" in made and Path(made).exists()
    stamp = pointer.stat().st_mtime_ns
    icons.publish(str(SHIPPED), "#db1f70", folder)
    assert pointer.stat().st_mtime_ns == stamp  # unchanged: not written again (the DLL would read it again)
    assert not list(folder.glob("*.tmp"))


def test_nothing_is_followed_when_chi_txt_cannot_be_written(tmp_path, monkeypatch):
    def fail(folder):
        raise OSError("no permission")

    monkeypatch.setattr(icons, "_share", fail)
    icons.publish(str(SHIPPED), monkey.GREEN, tmp_path / "made")
    assert icons.followed() == ""


def test_chinese_is_followed_and_english_is_not(tmp_path, monkeypatch):
    from monkime.pime import service
    from monkime.pime.service import MonkimeService
    from monkime.pime.settings import Settings

    monkeypatch.setattr(service, "taskbar_is_light", lambda: True)
    icons.publish(str(SHIPPED), "#db1f70", tmp_path / "made")
    s = MonkimeService.__new__(MonkimeService)
    s.cfg, s.icon_dir, s.english, s._badge = Settings(), str(SHIPPED.parent), False, False
    s.cfg.accent_color = "#db1f70"
    button = s._mode_button()
    assert button["iconFollows"] == str(tmp_path / "made" / "chi.txt")
    assert (tmp_path / "made" / "chi.txt").read_text(encoding="utf-8") == button["icon"]
    s.english = True
    assert s._mode_button()["iconFollows"] == ""


def test_applying_settings_updates_chi_txt(engine, monkeypatch):
    """The settings window changes the color: the backend says so at once (sync_engine), not with the next key."""
    from monkime.learning import UserModel
    from monkime.pime import server as backend

    monkeypatch.setattr(backend.sys, "platform", "win32")
    seen = []
    monkeypatch.setattr(icons, "publish", lambda shipped, accent: seen.append((Path(shipped).name, accent)))
    server = backend.Server(backend.Shared(engine, UserModel(), None), icon_dir=str(SHIPPED.parent))
    server.settings.accent_color = "#db1f70"
    server.sync_engine()
    assert seen[-1] == ("chi.ico", "#db1f70")
