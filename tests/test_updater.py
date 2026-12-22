"""Checking for updates (pime/updater.py): which release counts, the SHA-256 check, installing, skipping, the one-time hint, the menu."""

import hashlib
import os
import threading
import time
from pathlib import Path

import pytest

from monkime.pime import updater as up
from monkime.pime.settings import Settings, _valid
from monkime.pime.updater import Updater, parse_version, pick

PAYLOAD = b"MZ fake installer"
DIGEST = "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()


def release(tag, pre=False, draft=False, digest=DIGEST, exe=True):
    assets = [{"name": f"finite-monkime-setup-{tag.lstrip('v')}.exe", "size": len(PAYLOAD), "digest": digest,
               "browser_download_url": f"https://example/{tag}.exe"}] if exe else []
    return {"tag_name": tag, "prerelease": pre, "draft": draft, "html_url": f"https://github.com/{up.REPO}/releases/tag/{tag}", "assets": assets}


def test_version_order():
    vs = ["0.1.0-alpha", "0.1.0-alpha.2", "0.1.0-alpha.10", "0.1.0-beta", "0.1.0", "0.2.0-alpha", "0.10.0"]
    assert sorted(vs, key=parse_version) == vs
    assert parse_version("v1.2.3") == parse_version("1.2.3")
    assert parse_version("nightly") is None


@pytest.fixture(autouse=True)
def windows(monkeypatch):
    """The releases here have the Windows installer, whatever system runs the tests."""
    monkeypatch.setattr(up, "ASSET", ".exe")
    monkeypatch.setattr(up, "ON_MAC", False)


def test_a_mac_takes_the_pkg_and_opens_it(tmp_path, monkeypatch):
    rel = release("v0.2.0")
    assert pick([rel], "0.1.0").asset.endswith(".exe")
    monkeypatch.setattr(up, "ASSET", "-macos-arm64.pkg")
    monkeypatch.setattr(up, "ON_MAC", True)
    assert pick([rel], "0.1.0") is None  # no installer for a Mac in this release
    rel["assets"].append({"name": "finite-monkime-0.2.0-macos-arm64.pkg", "size": 1, "digest": DIGEST, "browser_download_url": "https://example/pkg"})
    assert pick([rel], "0.1.0").asset == "finite-monkime-0.2.0-macos-arm64.pkg"
    started = []
    monkeypatch.setattr(up.subprocess, "run", lambda cmd, **kw: started.append(cmd))
    up._start_installer(tmp_path / "x.pkg")
    assert started == [["open", str(tmp_path / "x.pkg")]]


def test_pick_channels():
    rels = [release("v0.1.0-alpha", pre=True), release("v0.1.0"), release("v0.2.0-beta", pre=True), release("v0.3.0", draft=True)]
    # a pre-release installed: pre-releases count
    assert pick(rels, "0.1.0-alpha").version == "0.2.0-beta"
    # a release installed: only releases
    assert pick(rels, "0.1.0") is None
    assert pick(rels, "0.0.9").version == "0.1.0"
    assert pick(rels, "0.1.0", channel="prerelease").version == "0.2.0-beta"
    assert pick(rels, "0.1.0-alpha", channel="stable").version == "0.1.0"
    # skipped, no installer, not newer
    assert pick(rels, "0.1.0-alpha", skipped="0.2.0-beta").version == "0.1.0"
    assert pick([release("v0.2.0", exe=False)], "0.1.0") is None
    assert pick([release("v0.1.0-alpha", pre=True)], "0.1.0-alpha") is None


def make(tmp_path, releases, payload=PAYLOAD, clock=lambda: 1000.0):
    launched = []

    def download(url, dest: Path, progress):
        downloads.append(url)
        dest.write_bytes(payload)
        progress(len(payload))

    downloads = []

    u = Updater("0.1.0-alpha", tmp_path / "updates", fetch=lambda url: releases, download=download, launch=launched.append, clock=clock)
    u.downloads = downloads
    return u, launched


def install(u, **kw):
    """install() and wait for its thread."""
    err = u.install(**kw)
    end = time.monotonic() + 10
    while u.busy:
        assert time.monotonic() < end
        time.sleep(0.005)
    return err


def test_check_downloads_nothing_until_install(tmp_path):
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    rel = u.check()
    assert rel.version == "0.2.0-alpha" and u.available() == rel
    assert u.status()["latest"] == "0.2.0-alpha" and u.status()["available"] and u.status()["phase"] == ""
    assert u.downloads == [] and not list((tmp_path / "updates").glob("*.exe*"))
    again, launched = make(tmp_path, [])  # the state survives a restart
    assert again.available().version == "0.2.0-alpha"
    order = []
    again._launch = lambda path: order.append(path)
    assert install(again, before=lambda: order.append("saved")) == "" and len(again.downloads) == 1
    assert order == ["saved", tmp_path / "updates" / "finite-monkime-setup-0.2.0-alpha.exe"]
    assert again.status()["started"] == "0.2.0-alpha" and not again.status()["error"]


def test_progress_and_one_installation_at_a_time(tmp_path):
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    u.check()
    half, go = threading.Event(), threading.Event()

    def download(url, dest, progress):
        u.downloads.append(url)
        progress(5)
        half.set()
        assert go.wait(10)
        dest.write_bytes(PAYLOAD)

    u._download = download
    assert u.install() == "" and half.wait(10)
    s = u.status()
    assert (s["phase"], s["done"], s["size"]) == ("download", 5, len(PAYLOAD))
    assert u.install() == "" and u.check() is None  # pressed again, or the daily check: nothing new begins
    go.set()
    assert install(u) == ""
    assert len(u.downloads) == 1 and len(launched) >= 1


def test_verified_file_is_not_downloaded_again(tmp_path):
    """The user refused administrator rights and tries again."""
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    u.check()
    install(u), install(u)
    assert len(u.downloads) == 1 and len(launched) == 2


def test_earlier_download_is_replaced(tmp_path):
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    u.check()
    install(u)
    u._fetch = lambda url: [release("v0.3.0-alpha", pre=True)]
    u.check()
    install(u)
    assert launched[-1].name == "finite-monkime-setup-0.3.0-alpha.exe"
    assert list((tmp_path / "updates").glob("*.exe*")) == [launched[-1]]


def test_mismatching_download_is_deleted(tmp_path):
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)], payload=b"something else")
    u.check()
    install(u)
    assert "SHA-256" in u.error and launched == [] and not u.status()["started"]
    assert not list((tmp_path / "updates").glob("*.exe*"))
    assert u.available() is not None  # can be tried again


def test_failed_download_can_be_tried_again(tmp_path):
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    u.check()
    good = u._download

    def fail(url, dest, progress):
        dest.write_bytes(b"MZ")
        raise OSError("connection lost")

    u._download = fail
    install(u)
    assert "connection lost" in u.status()["error"] and launched == []
    assert not list((tmp_path / "updates").glob("*.exe*"))
    u._download = good
    install(u)
    assert u.status()["error"] is None and len(launched) == 1


def test_no_digest_is_never_offered(tmp_path):
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True, digest=None)])
    u.check()
    assert u.available() is None and u.status()["latest"] == "0.2.0-alpha" and "SHA-256" in u.error
    assert install(u) and launched == [] and u.downloads == []


def test_installer_changed_after_download(tmp_path):
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    u.check()
    install(u)
    launched[0].write_bytes(b"swapped")
    install(u)
    assert len(u.downloads) == 2 and launched[1].read_bytes() == PAYLOAD


def test_offline_is_quiet(tmp_path):
    def fail(url):
        raise OSError("offline")

    u = Updater("0.1.0-alpha", tmp_path, fetch=fail)
    assert u.check() is None and "offline" in u.status()["error"] and not u.busy


def test_skip_and_announce_once(tmp_path):
    u, _ = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    u.check()
    assert u.announce().version == "0.2.0-alpha"
    assert u.announce() is None  # once per version
    u.skip("0.2.0-alpha")
    assert u.available() is None and u.status()["skipped"] == "0.2.0-alpha"
    u.skip(None)
    assert u.available() is not None


def test_settings():
    assert Settings().check_updates is True and Settings().update_channel == "auto"
    assert _valid("update_channel", "stable") and not _valid("update_channel", "nightly")
    assert _valid("check_updates", False) and not _valid("check_updates", "yes")


@pytest.fixture
def svc():
    from monkime.dictionary import Dictionary
    from monkime.engine import Engine
    from monkime.english import EnglishLexicon
    from monkime.learning import UserModel
    from monkime.pime.service import MonkimeService
    from monkime.session import Session

    return MonkimeService(Session(Engine(Dictionary.load(), EnglishLexicon.load()), UserModel()), app_lookup=lambda: "test.exe")


def test_menu_offers_available_update(svc):
    from monkime.pime.service import ID_UPDATE

    items = svc.handle({"method": "onMenu", "id": "windows-mode-icon"})["return"]
    assert all(i.get("id") != ID_UPDATE for i in items)
    started = []
    svc.update_available = lambda: "0.2.0"
    svc.install_update = lambda: started.append(1) or ""
    items = svc.handle({"method": "onMenu", "id": "windows-mode-icon"})["return"]
    assert items[0] == {"text": "安裝新版本 0.2.0 (&U)", "id": ID_UPDATE}
    svc.handle({"method": "onCommand", "id": ID_UPDATE, "type": 0})
    assert started == [1]


def test_server_hints_once_after_commit(tmp_path):
    from monkime import Dictionary, Engine, EnglishLexicon
    from monkime.learning import UserModel
    from monkime.pime.server import Server, Shared

    server = Server(Shared(Engine(Dictionary.load(), EnglishLexicon.load()), UserModel(), None))
    u, launched = make(tmp_path, [release("v0.2.0-alpha", pre=True)])
    u.check()
    server.updater = u
    svc = server._new_service()
    shown = []
    svc._message = lambda text, duration=2: shown.append(text)
    for _ in range(2):
        for k in "su3cl3":
            svc.s.type(k)
        svc.s.commit()
    assert len(shown) == 1 and "0.2.0-alpha" in shown[0]
    assert svc.update_available() == "0.2.0-alpha"
    server.settings.check_updates = False
    assert svc.update_available() == ""
    server.settings.check_updates = True
    opened = []
    server.open_settings = opened.append
    assert svc.install_update() == "" and opened == ["update"]  # from the menu: the window shows the progress
    end = time.monotonic() + 10
    while u.busy and time.monotonic() < end:
        time.sleep(0.005)
    assert len(launched) == 1


def test_installer_command_starts_it_silently_with_a_log(tmp_path):
    from monkime.pime.updater import installer_command

    exe = tmp_path / "updates" / "finite-monkime-setup-0.2.2-alpha.exe"
    cmd = installer_command(exe)
    assert cmd.startswith(f'@start "" "{exe}" /SILENT /SP- /NORESTART ')
    assert f'/LOG="{exe.parent / "install.log"}"' in cmd


def test_installer_is_handed_to_file_explorer(tmp_path, monkeypatch):
    """Not a child of the backend: PIMELauncher's job object would kill it when the installer stops the launcher."""
    import monkime.pime.updater as up

    started = []
    monkeypatch.setattr(up.subprocess, "Popen", lambda args, **kw: started.append(args))
    monkeypatch.setattr(up.os, "startfile", lambda *a, **kw: pytest.fail("os.startfile makes it a child of the backend"), raising=False)
    exe = tmp_path / "finite-monkime-setup-0.2.2-alpha.exe"
    up._start_installer(exe)
    cmd = tmp_path / "install.cmd"
    assert started == [["explorer.exe", str(cmd)]]
    assert cmd.read_bytes().decode("oem" if os.name == "nt" else "utf-8") == up.installer_command(exe)
