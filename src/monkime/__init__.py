"""Finite-monkime: smart Bopomofo conversion engine."""

from .dictionary import Dictionary
from .engine import Candidate, Engine, EngineConfig, Segment
from .english import EnglishLexicon

__version__ = "0.2.2-alpha"  # same as pyproject.toml (checked by tests and by scripts/build_installer.py)

__all__ = ["Candidate", "Dictionary", "Engine", "EngineConfig", "EnglishLexicon", "Segment"]
