r"""P-03 (T-015, CodeQL #9): the description tag scan is linear, and unchanged.

``re.compile(r"</?(\w+)[^>]*>").findall`` re-scanned to the end of the string
from every ``<`` when no ``>`` followed: ~7 s for a 200 KB description on a
laptop, and the field has no length limit. ``find_html_tag_names`` returns the
same tags in linear time.
"""

from __future__ import annotations

import random
import re
import time

import pytest

from app.modules.kdp_validation.compliance_scanner import ComplianceScanner
from app.modules.kdp_validation.schemas import ComplianceScanRequest

OLD = re.compile(r"</?(\w+)[^>]*>")  # the pattern CodeQL flagged (alert #9)

CURATED = [
    "",
    "plain text",
    "<p>Hello</p>",
    "<b>bold</b> and <i>italic</i><br/>",
    "<br>",
    "</>",
    "<>",
    "< p>",
    "<p",
    "<p attr='x'>text",
    "<P CLASS=a>x</P>",
    "<a href='x>y'>",
    "<<p>>",
    "<</p>",
    "</p/>",
    "<p\n class='x'>",
    "<_x>",
    "<1>",
    "<é>",
    "<日本語 a>",
    "a < b > c",
    "x<y<z>",
    "<a<b>",
    "<script>alert(1)</script><style>s</style>",
    "<p>unterminated <b",
    "<h1>T</h1><ul><li>1</li></ul>",
]


@pytest.mark.parametrize("text", CURATED)
def test_same_tags_as_the_old_regex_curated(text):
    from app.modules.kdp_validation.compliance_scanner import find_html_tag_names

    assert find_html_tag_names(text) == OLD.findall(text)


def test_same_tags_as_the_old_regex_random():
    from app.modules.kdp_validation.compliance_scanner import find_html_tag_names

    rng = random.Random(9)
    alphabet = "<>/ab_1 é\n\t=\"'<<>>"
    for _ in range(50_000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        assert find_html_tag_names(text) == OLD.findall(text), text


@pytest.mark.parametrize(
    "description",
    [
        "<a" * 100_000,  # 200 KB, many "<", no ">": quadratic for the old pattern
        "<a " * 70_000 + "x",
        "</" * 100_000,
        "<" * 200_000,
        "<a>" * 70_000,
    ],
    ids=["lt-name-no-gt", "lt-name-space", "lt-slash", "lt-only", "many-tags"],
)
def test_adversarial_description_scans_fast(description):
    scanner = ComplianceScanner()
    start = time.perf_counter()
    result = scanner.scan(ComplianceScanRequest(title="T", description=description))
    elapsed = time.perf_counter() - start
    # The old regex needed ~7 s on the first input; the linear scan takes ms.
    assert elapsed < 1.5, f"compliance scan took {elapsed:.2f}s"
    assert result is not None


def test_scanner_still_flags_disallowed_tags():
    result = ComplianceScanner().scan(
        ComplianceScanRequest(title="T", description="<p>Fine</p><table><tr><td>x</td></tr></table>")
    )
    tags = {i.details["tag"] for i in result.issues if i.rule == "description_html_tag"}
    assert {"table", "tr", "td"} <= tags
    assert "p" not in tags
