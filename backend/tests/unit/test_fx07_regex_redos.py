"""FX-07: polynomial-ReDoS fixes (CodeQL py/polynomial-redos alerts #8, #10, #11).

Three helpers used regexes that CodeQL flagged as polynomial on user input.
Each was replaced by linear, regex-free code.  These tests pin that:

1. Behaviour is identical: the ORIGINAL regex is kept here as an oracle and
   compared against the new code on hand-written representative inputs, edge
   cases, and a seeded random corpus over the characters that matter.
2. Pathological inputs (the shapes CodeQL reported) complete fast.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from app.modules.product_page_lab.analyzer import _has_bullet_points, analyze_blurb
from app.modules.product_page_lab.mobile_checker import _strip_html, check_mobile_display
from app.modules.style_cloning.ingestion import _split_rough_sentences, _split_sentences, ingest_text

# ---------------------------------------------------------------------------
# Oracles: the exact patterns as they were on main @ 86bd113
# ---------------------------------------------------------------------------

_ORIG_BULLET = re.compile(r"(?:^|\n)\s*[*\-•]\s")
_ORIG_TAG = re.compile(r"<[^>]+>")
_ORIG_SENTENCE_END = re.compile(
    r"(?<=[.!?])"  # after sentence-ending punctuation
    r'(?:\s*["”])?'  # optional closing quote
    r"\s+"  # whitespace
    r'(?=[A-Z“"])',  # next sentence starts with upper-case or opening quote
)


def _orig_has_bullet_points(text: str) -> bool:
    return bool(_ORIG_BULLET.search(text))


def _orig_strip_html(text: str) -> str:
    return _ORIG_TAG.sub("", text)


def _random_corpus(alphabet: str, count: int, max_len: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    return ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, max_len))) for _ in range(count)]


# Generous so a loaded CI runner doesn't flake; main took seconds-to-minutes.
_FAST_SECONDS = 1.0
_PATHOLOGICAL_LEN = 50_000


def _elapsed(fn, *args) -> float:
    start = time.perf_counter()
    fn(*args)
    return time.perf_counter() - start


# ---------------------------------------------------------------------------
# analyzer._has_bullet_points  (alert #8)
# ---------------------------------------------------------------------------

BULLET_CASES = [
    "",
    "plain blurb with no bullets",
    "* first point",
    "- dash point",
    "• unicode bullet",
    "Intro line\n* point one\n* point two",
    "Intro\n   - indented dash",
    "Intro\n\t• tab-indented bullet",
    "Intro\r\n* windows newline",
    "Intro\n\n\n- after blank lines",
    "*bold* not a bullet",
    "-5 degrees is not a bullet",
    "mid-line - dash is not at line start",
    "trailing bullet char *",
    "*",
    "-\n",
    "*\tbullet then tab",
    "* \nnext",
    "   \n  * spaces then newline then bullet",
    " * nbsp-indented bullet",
    " * line-separator-indented bullet",
    "\x1c- file-separator whitespace before dash",
    "a• em-space after bullet",
    "\n" * 10 + "x",
]


@pytest.mark.parametrize("text", BULLET_CASES)
def test_has_bullet_points_matches_original_regex(text: str) -> None:
    assert _has_bullet_points(text) == _orig_has_bullet_points(text)


def test_has_bullet_points_matches_original_on_random_corpus() -> None:
    alphabet = "\n\r\t   *-•ab."
    for text in _random_corpus(alphabet, count=20000, max_len=14, seed=807):
        assert _has_bullet_points(text) == _orig_has_bullet_points(text), repr(text)


def test_analyze_blurb_bullet_scoring_unchanged() -> None:
    with_bullets = "Can she survive?\n* A gripping plot\n* Unforgettable characters\nBuy now!"
    without = "Can she survive? A gripping plot with unforgettable characters. Buy now!"
    assert analyze_blurb(with_bullets).has_bullet_points is True
    assert analyze_blurb(without).has_bullet_points is False


def test_has_bullet_points_pathological_newlines_fast() -> None:
    text = "\n" * _PATHOLOGICAL_LEN + "x"
    assert _elapsed(_has_bullet_points, text) < _FAST_SECONDS
    assert _elapsed(analyze_blurb, text) < _FAST_SECONDS * 3


# ---------------------------------------------------------------------------
# mobile_checker._strip_html  (alert #11)
# ---------------------------------------------------------------------------

STRIP_CASES = [
    "",
    "no tags at all",
    "<b>Bold</b> and <i>italic</i>",
    "<p>Para</p><br/><ul><li>one</li></ul>",
    '<a href="x">link</a> text',
    "<>empty angle brackets<>",
    "a <> b",
    "<<b>nested open",
    "<b<i>>double",
    "unclosed <b tag",
    "stray > close",
    "> leading close <x>",
    "1 < 2 and 3 > 2",
    "<",
    ">",
    "<a",
    "<a>",
    "<<<",
    ">>>",
    "<\n>",
    "<b>—é</b>",
]


@pytest.mark.parametrize("text", STRIP_CASES)
def test_strip_html_matches_original_regex(text: str) -> None:
    assert _strip_html(text) == _orig_strip_html(text)


def test_strip_html_matches_original_on_random_corpus() -> None:
    for text in _random_corpus("<>ab \n", count=20000, max_len=16, seed=1107):
        assert _strip_html(text) == _orig_strip_html(text), repr(text)


@pytest.mark.parametrize(
    "text",
    ["<" * (4 * _PATHOLOGICAL_LEN), "<a" * (2 * _PATHOLOGICAL_LEN)],
    ids=["many-lt", "many-lt-a"],
)
def test_strip_html_pathological_fast(text: str) -> None:
    assert _elapsed(_strip_html, text) < _FAST_SECONDS


def test_check_mobile_display_pathological_blurb_fast() -> None:
    blurb = "<" * (4 * _PATHOLOGICAL_LEN)
    assert _elapsed(check_mobile_display, "Title", blurb, "Author") < _FAST_SECONDS * 3


# ---------------------------------------------------------------------------
# ingestion._split_rough_sentences / _split_sentences  (alert #10)
# ---------------------------------------------------------------------------

SENTENCE_CASES = [
    "",
    "One sentence only",
    "First sentence. Second sentence. Third one!",
    "Is it? Yes it is! Fine.",
    'He said "Stop." Then he left.',
    "He said “Stop.” Then he left.",
    'She asked, "Why?" "Because," he said.',
    'Ends with quote." lowercase next.',
    "Mr. Smith went to Washington. He liked it.",
    "Dr. Who arrived.  Two spaces before this.",
    "Line one.\nLine two.\n\nNew paragraph.",
    "Tabs.\t\tTabbed sentence.",
    "No space.Next sentence glued.",
    "lowercase. after period stays joined.",
    "Number. 42 is not uppercase.",
    'Quote then nothing."',
    "Trailing punctuation.   ",
    '.  " ',
    '."A',
    '. "A',
    '." A',
    '.""A',
    '. " "A',
    "e.g. Example follows. Next one.",
    "Wow!!! Amazing. Really?! Yes.",
    "Ellipsis... Next sentence.",
    "Unicode space. Next sentence.",
    "End. Em-space Next.",
]


@pytest.mark.parametrize("text", SENTENCE_CASES)
def test_split_rough_matches_original_regex(text: str) -> None:
    assert _split_rough_sentences(text) == _ORIG_SENTENCE_END.split(text)


def test_split_rough_matches_original_on_random_corpus() -> None:
    alphabet = '.!? \t\n"“”AaZ '
    for text in _random_corpus(alphabet, count=30000, max_len=14, seed=1069):
        assert _split_rough_sentences(text) == _ORIG_SENTENCE_END.split(text), repr(text)


def test_split_sentences_representative_output() -> None:
    text = 'Mr. Smith walked in. He said "Hello." Then he sat down! Was it late? Yes, very late.'
    assert _split_sentences(text) == [
        "Mr. Smith walked in.",
        'He said "Hello.',
        "Then he sat down!",
        "Was it late?",
        "Yes, very late.",
    ]


def test_ingest_text_sentence_count_unchanged() -> None:
    seg = ingest_text("The rain fell. The wind howled.\n\nShe waited. Nobody came.")
    assert seg.sentences == ["The rain fell.", "The wind howled.", "She waited.", "Nobody came."]


@pytest.mark.parametrize(
    "text",
    [
        "\t" * _PATHOLOGICAL_LEN,
        "." + "\t" * _PATHOLOGICAL_LEN,
        "." + " " * _PATHOLOGICAL_LEN + '"' + " " * _PATHOLOGICAL_LEN,
        ".\t" * (_PATHOLOGICAL_LEN // 2),
        '."' * (_PATHOLOGICAL_LEN // 2),
    ],
    ids=["tabs", "dot-tabs", "dot-spaces-quote-spaces", "dot-tab-repeated", "dot-quote-repeated"],
)
def test_split_sentences_pathological_fast(text: str) -> None:
    assert _elapsed(_split_sentences, text) < _FAST_SECONDS


def test_split_sentences_bare_punctuation_chunk_does_not_crash() -> None:
    # On main this raised IndexError: a rough chunk of bare punctuation has no
    # words, and ``rsplit(None, 1)[-1]`` indexed an empty list.
    assert _split_sentences(". Next sentence here.") == ["Next sentence here."]
    assert ingest_text("!  Then the story began.").sentences == ["Then the story began."]
