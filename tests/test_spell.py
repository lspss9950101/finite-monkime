import pytest

from monkime.dictionary import Dictionary
from monkime.engine import Engine
from monkime.english import EnglishLexicon
from monkime.learning import UserModel
from monkime.session import Session
from monkime.spell import Speller


@pytest.fixture(scope="module")
def speller():
    return Speller(EnglishLexicon.load())


@pytest.mark.parametrize("typed,fixed", [
    ("teh", "the"), ("hte", "the"), ("adn", "and"), ("recieve", "receive"), ("definately", "definitely"),
    ("seperate", "separate"), ("occured", "occurred"), ("becuase", "because"), ("pyhton", "python"),
    ("functoin", "function"), ("Teh", "The"), ("TEH", "THE"), ("dont", "don't"), ("im", "I'm"),
    ("thats", "that's"), ("youre", "you're"),
    ("dnot", "don't"), ("tommorow", "tomorrow"), ("recieev", "receive"), ("definatly", "definitely"),
    ("hellloo", "hello"), ("thier", "their"), ("confg", "config"), ("jsno", "json"),
])
def test_corrects_typos(speller, typed, fixed):
    assert speller.correction(typed) == fixed


@pytest.mark.parametrize("word", [
    "the", "from", "form", "monkey", "github", "GitHub", "kubectl", "json", "async", "cfg", "env", "tsx",
    "camelCase", "x86", "api", "cant", "its", "config", "repo",
])
def test_leaves_real_words_and_identifiers(speller, word):
    assert speller.correction(word) is None


def test_candidates_are_looser(speller):
    assert speller.correction("cant") is None and speller.candidates("cant")[0] == "can't"
    assert speller.candidates("monkey") == []  # correctly spelled: neighbors must be much more common before a suggestion is given


def test_spelling_in_candidate_list():
    engine = Engine(Dictionary.load(), EnglishLexicon.load())
    s = Session(engine, UserModel())
    for k in "teh":
        s.type(k)
    s.open_candidates()
    assert [c.text for c in s.candidates[:2]] == ["teh", "the"]
    s.select(1)
    assert s.commit() == "the"
    s = Session(engine, UserModel())
    s.show_spelling = False
    for k in "teh":
        s.type(k)
    s.open_candidates()
    assert "the" not in [c.text for c in s.candidates[:2]]


def test_fast_enough_for_every_keystroke(speller):
    import time

    speller.correction("warmup")
    for w in ("kubectlconfig", "asdfghjkl", "definatly", "accomodate"):
        t = time.perf_counter()
        speller.correction(w)
        assert time.perf_counter() - t < 0.05, w


def test_project_words_are_known_and_suggested():
    s = Speller(EnglishLexicon.load())
    assert s.candidates("monkmie") == []
    s.set_extra(["monkime", "typinglog"])
    assert s.known("monkime") and s.suggestions("monkime") == []  # correctly spelled project word: not corrected
    assert "monkime" in s.candidates("monkmie")
    assert "TYPINGLOG" in s.candidates("TYPINGLGO")  # all-uppercase is still corrected, and the uppercase is kept


def test_spelling_inside_code_segment():
    """English words in file names and paths that are misspelled: the candidate list fixes one character at a time, and picking keeps the corrected spelling."""
    engine = Engine(Dictionary.load(), EnglishLexicon.load())
    engine.set_project_words(["typinglog"])
    s = Session(engine, UserModel())
    for k in "DESGIN.md":
        s.type(k)
    s.open_candidates()
    texts = [c.text for c in s.candidates]
    assert texts[:2] == ["DESGIN.md", "DESIGN.md"]
    s.select(1)
    assert s.commit() == "DESIGN.md"
    for k in "src/TYPINGLGO.py":
        s.type(k)
    s.open_candidates()
    assert "src/TYPINGLOG.py" in [c.text for c in s.candidates]
