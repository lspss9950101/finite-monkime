"""Starting the backend: the engine loads while the main thread waits for the first request."""

import subprocess
import sys
import threading

import pytest

CHILD = """
import sys, threading
from monkime.pime.server import take_stdin
stdin = take_stdin()
def load():
    import onnxruntime
    print("loaded", flush=True)
threading.Timer(0.5, load).start()
for line in stdin:
    print("got " + line.strip(), flush=True)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pipes")
def test_libraries_load_while_waiting_for_the_first_request():
    pytest.importorskip("onnxruntime")
    p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", CHILD], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         encoding="utf-8")
    killer = threading.Timer(30, p.kill)  # without take_stdin it waits for the first line
    killer.start()
    try:
        assert p.stdout.readline() == "loaded\n"
        p.stdin.write("早安\n")
        p.stdin.flush()
        assert p.stdout.readline() == "got 早安\n"
        p.stdin.close()
        assert p.wait(timeout=10) == 0
    finally:
        killer.cancel()
        p.kill()
        p.stdout.close()
