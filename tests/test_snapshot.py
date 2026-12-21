"""The saved dictionary (snapshot.py): the same as the computed one, and not used when it was made from something else."""

import pytest

from monkime import dictionary, snapshot
from monkime.completion import Lexicon
from monkime.dictionary import Dictionary


@pytest.fixture(scope="module")
def saved(tmp_path_factory):
    return snapshot.save(tmp_path_factory.mktemp("snapshot") / "snapshot.bin")


def test_the_same_as_computed(saved):
    d, zh = snapshot.load(saved)
    fresh = Dictionary.load()
    assert d.__dict__ == fresh.__dict__
    assert list(d.by_bases) == list(fresh.by_bases)  # (the order decides between equals)
    assert type(next(iter(d.by_bases.values()))[0]) is dictionary.Entry
    want = Lexicon.from_dictionary(fresh)
    assert zh.state() == want.state()
    r = max(want.freq, key=want.freq.get)
    assert zh.prior(r[:1]) == want.prior(r[:1])


def test_not_used_when_a_word_list_changed(saved, tmp_path, monkeypatch):
    changed = tmp_path / dictionary.DEFAULT_FORUM_WORDS.name
    changed.write_text("# another list\n", encoding="utf-8")
    monkeypatch.setattr(dictionary, "DEFAULT_FORUM_WORDS", changed)
    assert snapshot.load(saved) is None


def test_not_used_with_another_python(saved, monkeypatch):
    monkeypatch.setattr(snapshot.sys, "version", "3.99.0 (main)")
    assert snapshot.load(saved) is None


def test_not_used_when_missing_or_damaged(saved, tmp_path):
    assert snapshot.load(tmp_path / "none.bin") is None
    data = saved.read_bytes()
    for name, content in (("short.bin", data[: len(data) // 2]), ("empty.bin", b""), ("flipped.bin", data[:-9] + b"\0\1\2" + data[-6:])):
        (tmp_path / name).write_bytes(content)
        assert snapshot.load(tmp_path / name) is None
