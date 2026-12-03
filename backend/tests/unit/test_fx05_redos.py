"""FX-05: linear replacements for the polynomial regexes CodeQL flagged.

``<[^>]*>`` / ``<[^>]+>`` (service.count_words, tiptap_converter._strip_html)
and the raw-text passive-voice pattern in router.compute_readability became
reachable from HTTP with unbounded chapter text. Each replacement is checked
against the old regex on representative and randomised inputs, and on an
adversarial input that would take the old pattern quadratic time.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from app.modules.ai_writing.router import count_simple_passives
from app.modules.ai_writing.service import count_words
from app.modules.ai_writing.tiptap_converter import _strip_html, strip_tags

OLD_TAG_STAR = re.compile(r"<[^>]*>")
OLD_TAG_PLUS = re.compile(r"<[^>]+>")
OLD_PASSIVE = re.compile(r"\b(was|were|been|being|is|are|am)\b\s+\w+ed\b", re.IGNORECASE)

REPRESENTATIVE_HTML = [
    "",
    "plain text, no tags",
    "<p>Hello</p><p>world</p>",
    '<p class="lead">one <strong>two</strong> three</p>',
    "a < b and c > d",
    "a<b<c>d",
    "<>empty<> tags <b>bold</b>",
    "unclosed <p never closes",
    "x>y>z<",
    "<<<>>>",
    "<br/><img src='a.png' alt=\"x\"/>text",
    "multi\nline <div\nclass='x'>body</div>",
    "<p>Ünïcödé — “quotes”</p>",
]

REPRESENTATIVE_TEXT = [
    "",
    "The ball was kicked by the boy.",
    "It is finished. They were warned, and he was surprised.",
    "WAS KICKED and Is Wanted and am tired",
    "this walked; xis walked; x-is walked; is, walked",
    "was walked-in was walked_x were bed was ed",
    "been\tdelayed\nbeing   watched",
    "is is walked was was jumped",
    "Er ist gegangen. It was naïveed.",
    "was 123ed was _ed",
]


def _fuzz(alphabet: str, n: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    return ["".join(rng.choice(alphabet) for _ in range(rng.randint(0, 60))) for _ in range(n)]


@pytest.mark.parametrize("text", REPRESENTATIVE_HTML + _fuzz("<>ab /\n", 400, 1))
def test_strip_tags_matches_the_old_patterns(text):
    assert strip_tags(text, " ") == OLD_TAG_STAR.sub(" ", text)
    assert strip_tags(text, "") == OLD_TAG_STAR.sub("", text)
    assert strip_tags(text, "", allow_empty=False) == OLD_TAG_PLUS.sub("", text)
    assert _strip_html(text) == OLD_TAG_PLUS.sub("", text).strip()
    assert count_words(text) == len(OLD_TAG_STAR.sub(" ", text).split())


@pytest.mark.parametrize(
    "text",
    REPRESENTATIVE_TEXT + _fuzz(" \t.,-_eisdwaborEDIS", 600, 2) + _fuzz(" ised", 300, 3),
)
def test_passive_count_matches_the_old_pattern(text):
    assert count_simple_passives(text) == len(OLD_PASSIVE.findall(text))


def test_passive_count_matches_on_generated_sentences():
    rng = random.Random(4)
    words = ["was", "Were", "is", "am", "been", "being", "are", "walked", "jumped", "bed", "ed", "x-is", "the", "red,"]
    seps = [" ", "  ", "\t", "\n", ", ", "-", "_", ". "]
    for _ in range(500):
        text = "".join(rng.choice(words) + rng.choice(seps) for _ in range(rng.randint(1, 20)))
        assert count_simple_passives(text) == len(OLD_PASSIVE.findall(text)), text


ADVERSARIAL_TAGS = "<" * 200_000 + "x"
ADVERSARIAL_PASSIVE = ("is " * 50_000) + "a" * 200_000


def test_tag_stripping_is_linear_on_adversarial_input():
    start = time.perf_counter()
    assert strip_tags(ADVERSARIAL_TAGS, " ") == ADVERSARIAL_TAGS
    assert _strip_html(ADVERSARIAL_TAGS) == ADVERSARIAL_TAGS
    assert count_words(ADVERSARIAL_TAGS) == 1
    # The old pattern scans to the end from every "<": ~2e10 steps here.
    assert time.perf_counter() - start < 1.0


def test_passive_count_is_linear_on_adversarial_input():
    start = time.perf_counter()
    assert count_simple_passives(ADVERSARIAL_PASSIVE) == 0
    assert count_simple_passives("was " + "e" * 500_000 + "d") == 1
    assert time.perf_counter() - start < 1.0
