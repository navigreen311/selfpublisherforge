"""P-13: the coloring vectoriser traces real paths; nutrition is a labelled estimate.

On main the vectoriser returned a fixed blank SVG (a white rect and a comment)
whatever the input, and nutrition was ``len(ingredients) * 80`` calories.
"""

from __future__ import annotations

import io
import re
from uuid import uuid4

import pytest
from PIL import Image, ImageDraw

from app.modules.specialty.coloring import service as coloring_service
from app.modules.specialty.coloring.vectorize import trace_to_svg
from app.modules.specialty.cookbook.nutrition import estimate_nutrition, parse_amount


def _png(draw_fn, size=(200, 120)) -> bytes:
    img = Image.new("L", size, 255)
    draw_fn(ImageDraw.Draw(img))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _path_d(svg: bytes) -> str:
    match = re.search(rb'<path [^>]*d="([^"]*)"', svg)
    assert match, svg[:300]
    return match.group(1).decode()


@pytest.mark.asyncio
async def test_raster_to_svg_traces_the_drawn_outline():
    """A ring of ink becomes two closed loops (outside edge and hole)."""
    image = _png(lambda d: d.rectangle([20, 20, 180, 100], outline=0, width=6))

    svg = await coloring_service._raster_to_svg(image, uuid4())

    d = _path_d(svg)
    assert d.count("M") == 2 and d.count("Z") == 2
    assert "M20 20" in d  # the outer edge sits where the rectangle was drawn
    assert b'viewBox="0 0 200 120"' in svg


@pytest.mark.asyncio
async def test_different_drawings_give_different_svgs():
    one = await coloring_service._raster_to_svg(
        _png(lambda d: d.ellipse([10, 10, 90, 90], outline=0, width=4)), uuid4()
    )
    two = await coloring_service._raster_to_svg(_png(lambda d: d.line([0, 60, 200, 60], fill=0, width=8)), uuid4())
    assert _path_d(one) != _path_d(two)


def test_trace_scales_back_to_source_size():
    image = _png(lambda d: d.rectangle([100, 100, 1900, 1200], outline=0, width=20), size=(2000, 1300))
    result = trace_to_svg(image, max_side=500)
    assert result.traced_width == 500
    assert b'viewBox="0 0 2000 1300"' in result.svg
    assert result.path_count == 2


@pytest.mark.asyncio
async def test_blank_or_garbage_input_is_refused_not_a_blank_svg():
    from app.core.exceptions import AppException

    with pytest.raises(AppException) as blank:
        await coloring_service._raster_to_svg(_png(lambda d: None), uuid4())
    assert blank.value.status_code == 422
    with pytest.raises(AppException):
        await coloring_service._raster_to_svg(b"not an image", uuid4())


def test_specks_are_dropped():
    image = _png(lambda d: (d.point((5, 5), fill=0), d.rectangle([40, 40, 160, 100], outline=0, width=5)))
    assert trace_to_svg(image).path_count == 2


# ---------------------------------------------------------------------------
# Nutrition
# ---------------------------------------------------------------------------


def test_nutrition_is_computed_from_ingredients_and_labelled_an_estimate():
    ingredients = [
        {"name": "all-purpose flour", "amount": "2", "unit": "cups"},  # 250 g -> 910 kcal
        {"name": "eggs", "amount": 2, "unit": ""},  # 100 g -> 143 kcal
        {"name": "butter", "amount": "1/2", "unit": "cup"},  # 113.5 g -> 813.8 kcal
        {"name": "unicorn dust", "amount": "1", "unit": "tsp"},
    ]
    result = estimate_nutrition(ingredients, servings=4)

    assert result["estimate"] is True
    assert "not a laboratory analysis" in result["disclaimer"]
    assert result["unmatched_ingredients"] == ["unicorn dust"]
    assert result["coverage"] == 0.75
    assert result["calories"] == round((910 + 143 + 813.795) / 4)
    assert result["fat_g"] == pytest.approx((2.5 + 9.5 + 92.04) / 4, abs=0.2)


def test_nutrition_is_not_a_count_of_ingredients():
    light = estimate_nutrition([{"name": "spinach", "amount": "1", "unit": "cup"}], servings=1)
    heavy = estimate_nutrition([{"name": "olive oil", "amount": "1", "unit": "cup"}], servings=1)
    assert light["calories"] < 20 < 1000 < heavy["calories"]


def test_nothing_matched_means_no_figures():
    result = estimate_nutrition([{"name": "mystery", "amount": "3", "unit": "cups"}], servings=2)
    assert result["calories"] is None and result["sodium_mg"] is None
    assert result["estimate"] is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("2", 2.0), ("1/2", 0.5), ("1 1/2", 1.5), ("2-3", 2.0), (3, 3.0), ("", None), ("abc", None), ("½", 0.5)],
)
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == expected
