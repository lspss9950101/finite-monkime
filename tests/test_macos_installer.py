"""The scripts in the macOS installer (frontend/macos/Installer/scripts)."""

import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="macOS only")
PREINSTALL = Path(__file__).parents[1] / "frontend" / "macos" / "Installer" / "scripts" / "preinstall"


@pytest.mark.parametrize("stubborn", [False, True])
def test_the_settings_window_is_closed_before_an_installation(tmp_path, stubborn):
    """Only the one of the app that is replaced, also when it does not react; the input method itself goes on."""
    def start(where: Path, module: str) -> subprocess.Popen:
        # only the command line counts: a shell under the name of the app's Python
        name = where / "Monkime.app" / "Contents" / "Resources" / "python" / "bin" / "python3"
        trap = "trap '' TERM; " if stubborn else ""
        p = subprocess.Popen([name, "-c", trap + "echo up; while :; do sleep 0.1; done", "-X", "utf8", "-m", module, "--from-backend"],
                             executable="/bin/bash", stdout=subprocess.PIPE)
        assert p.stdout.readline() == b"up\n"
        return p

    here, other = tmp_path / "Input Methods (1)+", tmp_path / "other"
    window, server, elsewhere = started = [start(here, "monkime.pime.settings_ui"), start(here, "monkime.pime.server"), start(other, "monkime.pime.settings_ui")]
    try:
        subprocess.run([PREINSTALL, "x.pkg", here, "/"], check=True, timeout=20)
        window.wait(3)
        time.sleep(0.2)
        assert server.poll() is None and elsewhere.poll() is None
    finally:
        for p in started:
            p.kill()
            p.wait()
            p.stdout.close()


def test_nothing_to_close_does_not_stop_the_installation(tmp_path):
    assert subprocess.run([PREINSTALL, "x.pkg", tmp_path, "/"], timeout=20).returncode == 0
