"""Backend for the PIME frontend (stage 7).

PIME's (https://github.com/EasyIME/PIME) TSF text service turns keystroke events into one JSON message per line via PIMELauncher and writes them to the backend process's stdin; the backend writes its replies (composition string, candidates, committed string, ...) to stdout.

This package is that backend. It runs on our own Python (.venv) and does not depend on PIME's bundled Python or its Python files.
Installation: see scripts/install_pime.py.

- keys.py: Windows virtual key codes and key events
- service.py: keystroke -> Session action; builds PIME replies (no I/O, so it can be tested directly)
- server.py: stdin/stdout protocol, the shared engine and user model, saving
- winctx.py: foreground program name (the context layer for learning)
"""
