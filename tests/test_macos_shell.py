"""The macOS shell (frontend/macos) typing through the real backend; see frontend/macos/Tests/main.swift."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "frontend" / "macos"


@pytest.mark.skipif(sys.platform != "darwin" or shutil.which("swiftc") is None, reason="needs macOS and swiftc")
def test_shell_types_through_the_backend(tmp_path):
    sources = [p for p in sorted((SRC / "Sources").glob("*.swift")) if p.name not in ("main.swift", "InputController.swift")]
    program = tmp_path / "shelltest"
    subprocess.run(["swiftc", "-swift-version", "5", "-module-cache-path", ROOT / "build" / "macos" / "modules", "-o", program,
                    *sources, SRC / "Tests" / "main.swift"], check=True)
    home = Path(tempfile.mkdtemp(dir="/tmp"))  # a socket address holds only 104 bytes
    try:
        r = subprocess.run([program, home / "Library" / "Application Support" / "finite-monkime", tmp_path / "list.png",
                            sys.executable, "-X", "utf8", "-m", "monkime.pime.server"],
                           env={**os.environ, "HOME": str(home), "CFFIXED_USER_HOME": str(home)}, capture_output=True, text=True, timeout=90)
    finally:
        shutil.rmtree(home, ignore_errors=True)
    assert r.returncode == 0, r.stdout + r.stderr
