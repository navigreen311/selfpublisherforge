"""Recipe nutrition **estimate** from a bundled reference table.

This is an estimate, and every result says so. Values per 100 g are rounded
reference figures in line with USDA FoodData Central (SR Legacy) for the
plain, raw or standard form of each ingredient; brands, varieties and cooking
change them. Amounts are converted to grams with typical kitchen densities and
unit weights. Ingredients the table does not know are listed as unmatched and
contribute nothing -- they are never guessed -- and the result reports what
share of the ingredients it could account for.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

ESTIMATE_METHOD = "bundled reference table (values per 100 g in line with USDA FoodData Central SR Legacy)"
ESTIMATE_DISCLAIMER = (
    "Estimated from typical values for common ingredients; not a laboratory analysis. "
    "Unmatched ingredients are excluded. Check before printing nutrition facts."
)


@dataclass(frozen=True)
class Food:
    """Per-100 g values and kitchen conversions for one ingredient."""

    kcal: float
    protein: float
    carbs: float
    fat: float
    fiber: float
    sugar: float
    sodium_mg: float
    grams_per_cup: float | None = None
    grams_each: float | None = None  # one "piece" / unit-less count


# Keys are matched against the ingredient name (longest key first), so
# "brown sugar" wins over "sugar" and "olive oil" over "oil".
FOODS: dict[str, Food] = {
    "all-purpose flour": Food(364, 10.3, 76.3, 1.0, 2.7, 0.3, 2, grams_per_cup=125),
    "flour": Food(364, 10.3, 76.3, 1.0, 2.7, 0.3, 2, grams_per_cup=125),
    "whole wheat flour": Food(340, 13.2, 72.0, 2.5, 10.7, 0.4, 2, grams_per_cup=120),
    "brown sugar": Food(380, 0.1, 98.1, 0.0, 0.0, 97.0, 28, grams_per_cup=220),
    "powdered sugar": Food(389, 0.0, 99.8, 0.0, 0.0, 97.8, 2, grams_per_cup=120),
    "sugar": Food(387, 0.0, 100.0, 0.0, 0.0, 99.8, 1, grams_per_cup=200),
    "honey": Food(304, 0.3, 82.4, 0.0, 0.2, 82.1, 4, grams_per_cup=340),
    "maple syrup": Food(260, 0.0, 67.0, 0.1, 0.0, 60.5, 12, grams_per_cup=315),
    "salt": Food(0, 0.0, 0.0, 0.0, 0.0, 0.0, 38758, grams_per_cup=292),
    "baking powder": Food(53, 0.0, 27.7, 0.0, 0.2, 0.0, 10600, grams_per_cup=220),
    "baking soda": Food(0, 0.0, 0.0, 0.0, 0.0, 0.0, 27360, grams_per_cup=220),
    "butter": Food(717, 0.9, 0.1, 81.1, 0.0, 0.1, 11, grams_per_cup=227),
    "olive oil": Food(884, 0.0, 0.0, 100.0, 0.0, 0.0, 2, grams_per_cup=216),
    "vegetable oil": Food(884, 0.0, 0.0, 100.0, 0.0, 0.0, 0, grams_per_cup=218),
    "oil": Food(884, 0.0, 0.0, 100.0, 0.0, 0.0, 0, grams_per_cup=218),
    "egg": Food(143, 12.6, 0.7, 9.5, 0.0, 0.4, 142, grams_each=50),
    "eggs": Food(143, 12.6, 0.7, 9.5, 0.0, 0.4, 142, grams_each=50),
    "milk": Food(61, 3.2, 4.8, 3.3, 0.0, 5.1, 43, grams_per_cup=244),
    "heavy cream": Food(340, 2.8, 2.7, 36.1, 0.0, 2.9, 27, grams_per_cup=238),
    "cream cheese": Food(342, 5.9, 4.1, 34.2, 0.0, 3.2, 321, grams_per_cup=232),
    "sour cream": Food(198, 2.4, 4.6, 19.4, 0.0, 3.4, 31, grams_per_cup=230),
    "yogurt": Food(61, 3.5, 4.7, 3.3, 0.0, 4.7, 46, grams_per_cup=245),
    "cheddar": Food(403, 22.9, 3.1, 33.3, 0.0, 0.5, 653, grams_per_cup=113),
    "parmesan": Food(431, 38.5, 4.1, 28.6, 0.0, 0.9, 1529, grams_per_cup=100),
    "mozzarella": Food(280, 27.5, 3.1, 17.1, 0.0, 1.2, 627, grams_per_cup=112),
    "cheese": Food(403, 22.9, 3.1, 33.3, 0.0, 0.5, 653, grams_per_cup=113),
    "chicken breast": Food(120, 22.5, 0.0, 2.6, 0.0, 0.0, 45, grams_each=174),
    "chicken": Food(143, 17.4, 0.0, 8.1, 0.0, 0.0, 77, grams_each=174),
    "ground beef": Food(254, 17.2, 0.0, 20.0, 0.0, 0.0, 66),
    "beef": Food(250, 26.0, 0.0, 15.0, 0.0, 0.0, 72),
    "pork": Food(242, 27.3, 0.0, 13.9, 0.0, 0.0, 62),
    "bacon": Food(417, 12.6, 1.4, 39.7, 0.0, 0.0, 833, grams_each=12),
    "salmon": Food(208, 20.4, 0.0, 13.4, 0.0, 0.0, 59),
    "tuna": Food(116, 25.5, 0.0, 0.8, 0.0, 0.0, 247),
    "shrimp": Food(85, 20.1, 0.0, 0.5, 0.0, 0.0, 119),
    "tofu": Food(76, 8.1, 1.9, 4.8, 0.3, 0.6, 7, grams_per_cup=248),
    "white rice": Food(365, 7.1, 80.0, 0.7, 1.3, 0.1, 5, grams_per_cup=185),
    "brown rice": Food(370, 7.9, 77.2, 2.9, 3.5, 0.9, 7, grams_per_cup=190),
    "rice": Food(365, 7.1, 80.0, 0.7, 1.3, 0.1, 5, grams_per_cup=185),
    "pasta": Food(371, 13.0, 74.7, 1.5, 3.2, 2.7, 6, grams_per_cup=100),
    "spaghetti": Food(371, 13.0, 74.7, 1.5, 3.2, 2.7, 6, grams_per_cup=100),
    "oats": Food(389, 16.9, 66.3, 6.9, 10.6, 0.0, 2, grams_per_cup=80),
    "bread": Food(265, 9.0, 49.0, 3.2, 2.7, 5.0, 491, grams_each=28),
    "potato": Food(77, 2.0, 17.5, 0.1, 2.2, 0.8, 6, grams_per_cup=150, grams_each=213),
    "sweet potato": Food(86, 1.6, 20.1, 0.1, 3.0, 4.2, 55, grams_per_cup=133, grams_each=130),
    "onion": Food(40, 1.1, 9.3, 0.1, 1.7, 4.2, 4, grams_per_cup=160, grams_each=110),
    "garlic": Food(149, 6.4, 33.1, 0.5, 2.1, 1.0, 17, grams_each=3),
    "carrot": Food(41, 0.9, 9.6, 0.2, 2.8, 4.7, 69, grams_per_cup=128, grams_each=61),
    "celery": Food(16, 0.7, 3.0, 0.2, 1.6, 1.3, 80, grams_per_cup=101, grams_each=40),
    "tomato": Food(18, 0.9, 3.9, 0.2, 1.2, 2.6, 5, grams_per_cup=180, grams_each=123),
    "bell pepper": Food(31, 1.0, 6.0, 0.3, 2.1, 4.2, 4, grams_per_cup=149, grams_each=119),
    "spinach": Food(23, 2.9, 3.6, 0.4, 2.2, 0.4, 79, grams_per_cup=30),
    "broccoli": Food(34, 2.8, 6.6, 0.4, 2.6, 1.7, 33, grams_per_cup=91),
    "mushroom": Food(22, 3.1, 3.3, 0.3, 1.0, 2.0, 5, grams_per_cup=70, grams_each=18),
    "zucchini": Food(17, 1.2, 3.1, 0.3, 1.0, 2.5, 8, grams_per_cup=124, grams_each=196),
    "lettuce": Food(15, 1.4, 2.9, 0.2, 1.3, 0.8, 28, grams_per_cup=47),
    "cucumber": Food(15, 0.7, 3.6, 0.1, 0.5, 1.7, 2, grams_per_cup=119, grams_each=301),
    "apple": Food(52, 0.3, 13.8, 0.2, 2.4, 10.4, 1, grams_per_cup=125, grams_each=182),
    "banana": Food(89, 1.1, 22.8, 0.3, 2.6, 12.2, 1, grams_per_cup=150, grams_each=118),
    "lemon juice": Food(22, 0.4, 6.9, 0.2, 0.3, 2.5, 1, grams_per_cup=244),
    "lemon": Food(29, 1.1, 9.3, 0.3, 2.8, 2.5, 2, grams_each=58),
    "strawberries": Food(32, 0.7, 7.7, 0.3, 2.0, 4.9, 1, grams_per_cup=152),
    "blueberries": Food(57, 0.7, 14.5, 0.3, 2.4, 10.0, 1, grams_per_cup=148),
    "black beans": Food(132, 8.9, 23.7, 0.5, 8.7, 0.3, 1, grams_per_cup=172),
    "chickpeas": Food(164, 8.9, 27.4, 2.6, 7.6, 4.8, 7, grams_per_cup=164),
    "lentils": Food(116, 9.0, 20.1, 0.4, 7.9, 1.8, 2, grams_per_cup=198),
    "almonds": Food(579, 21.2, 21.6, 49.9, 12.5, 4.4, 1, grams_per_cup=143),
    "walnuts": Food(654, 15.2, 13.7, 65.2, 6.7, 2.6, 2, grams_per_cup=117),
    "peanut butter": Food(588, 25.1, 20.0, 50.4, 6.0, 9.2, 459, grams_per_cup=258),
    "chocolate chips": Food(479, 4.2, 63.9, 29.7, 5.9, 54.5, 11, grams_per_cup=170),
    "cocoa powder": Food(228, 19.6, 57.9, 13.7, 37.0, 1.8, 21, grams_per_cup=86),
    "vanilla extract": Food(288, 0.1, 12.7, 0.1, 0.0, 12.7, 9, grams_per_cup=208),
    "soy sauce": Food(53, 8.1, 4.9, 0.6, 0.8, 0.4, 5493, grams_per_cup=255),
    "vinegar": Food(18, 0.0, 0.0, 0.0, 0.0, 0.0, 2, grams_per_cup=239),
    "water": Food(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, grams_per_cup=237),
    "chicken broth": Food(15, 1.0, 1.4, 0.5, 0.0, 0.7, 343, grams_per_cup=240),
    "broth": Food(15, 1.0, 1.4, 0.5, 0.0, 0.7, 343, grams_per_cup=240),
    "tomato sauce": Food(24, 1.2, 5.3, 0.3, 1.5, 3.6, 474, grams_per_cup=245),
    "black pepper": Food(251, 10.4, 64.0, 3.3, 25.3, 0.6, 20, grams_per_cup=110),
    "cinnamon": Food(247, 4.0, 80.6, 1.2, 53.1, 2.2, 10, grams_per_cup=125),
}

_UNIT_GRAMS: dict[str, float] = {
    "g": 1.0,
    "gram": 1.0,
    "grams": 1.0,
    "kg": 1000.0,
    "oz": 28.35,
    "ounce": 28.35,
    "ounces": 28.35,
    "lb": 453.6,
    "lbs": 453.6,
    "pound": 453.6,
    "pounds": 453.6,
}
# Volume units as a fraction of a US cup.
_UNIT_CUPS: dict[str, float] = {
    "cup": 1.0,
    "cups": 1.0,
    "c": 1.0,
    "tbsp": 1 / 16,
    "tablespoon": 1 / 16,
    "tablespoons": 1 / 16,
    "tsp": 1 / 48,
    "teaspoon": 1 / 48,
    "teaspoons": 1 / 48,
    "ml": 1 / 236.6,
    "milliliter": 1 / 236.6,
    "milliliters": 1 / 236.6,
    "l": 1000 / 236.6,
    "liter": 1000 / 236.6,
    "liters": 1000 / 236.6,
    "pinch": 1 / 768,
    "dash": 1 / 384,
}
_COUNT_UNITS = {
    "",
    "whole",
    "piece",
    "pieces",
    "each",
    "large",
    "medium",
    "small",
    "clove",
    "cloves",
    "slice",
    "slices",
}

_FRACTION = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
_MIXED = re.compile(r"^\s*(\d+)\s+(\d+)\s*/\s*(\d+)\s*$")
_LEADING_NUMBER = re.compile(r"^\s*(\d+(?:\.\d+)?)")
_UNICODE_FRACTIONS = {"½": 0.5, "⅓": 1 / 3, "⅔": 2 / 3, "¼": 0.25, "¾": 0.75, "⅛": 0.125}


def parse_amount(raw: Any) -> float | None:
    """Parse "2", "1/2", "1 1/2", "2-3" (lower bound), "½" into a number."""
    if raw is None:
        return None
    if isinstance(raw, int | float):
        return float(raw) if raw > 0 else None
    text = str(raw).strip()[:32]
    if not text:
        return None
    for symbol, value in _UNICODE_FRACTIONS.items():
        if symbol in text:
            whole = text.replace(symbol, "").strip()
            return (float(whole) if whole.replace(".", "", 1).isdigit() else 0.0) + value
    text = text.split("-")[0].split("–")[0].strip()
    if m := _MIXED.match(text):
        return int(m.group(1)) + int(m.group(2)) / max(1, int(m.group(3)))
    if m := _FRACTION.match(text):
        return int(m.group(1)) / max(1, int(m.group(2)))
    if m := _LEADING_NUMBER.match(text):
        value = float(m.group(1))
        return value if value > 0 else None
    return None


def match_food(name: str) -> tuple[str, Food] | None:
    lowered = " " + re.sub(r"[^a-z ]", " ", name.lower()) + " "
    for key in sorted(FOODS, key=len, reverse=True):
        if f" {key} " in lowered or f" {key}s " in lowered:
            return key, FOODS[key]
    return None


def grams_for(amount: float, unit: str, food: Food) -> float | None:
    unit = unit.strip().lower().rstrip(".")
    if unit in _UNIT_GRAMS:
        return amount * _UNIT_GRAMS[unit]
    if unit in _UNIT_CUPS:
        return amount * _UNIT_CUPS[unit] * food.grams_per_cup if food.grams_per_cup else None
    if unit in _COUNT_UNITS:
        return amount * food.grams_each if food.grams_each else None
    return None


def estimate_nutrition(ingredients: list[dict[str, Any]], servings: int) -> dict[str, Any]:
    """Estimate per-serving nutrition for *ingredients*.

    Returns the per-serving figures (``None`` when nothing could be matched),
    the matched/unmatched breakdown and the estimate labels.
    """
    servings = max(1, servings)
    totals = {"calories": 0.0, "protein_g": 0.0, "carbs_g": 0.0, "fat_g": 0.0, "fiber_g": 0.0, "sugar_g": 0.0}
    sodium = 0.0
    matched: list[dict[str, Any]] = []
    unmatched: list[str] = []

    for ing in ingredients:
        name = str(ing.get("name") or ing.get("item") or "").strip()
        if not name:
            continue
        found = match_food(name)
        amount = parse_amount(ing.get("amount") if ing.get("amount") is not None else ing.get("quantity"))
        unit = str(ing.get("unit") or "")
        grams = grams_for(amount, unit, found[1]) if found and amount else None
        if found is None or grams is None:
            unmatched.append(name)
            continue
        key, food = found
        factor = grams / 100.0
        totals["calories"] += food.kcal * factor
        totals["protein_g"] += food.protein * factor
        totals["carbs_g"] += food.carbs * factor
        totals["fat_g"] += food.fat * factor
        totals["fiber_g"] += food.fiber * factor
        totals["sugar_g"] += food.sugar * factor
        sodium += food.sodium_mg * factor
        matched.append({"name": name, "matched_as": key, "grams": round(grams, 1)})

    counted = len(matched) + len(unmatched)
    labels = {
        "estimate": True,
        "method": ESTIMATE_METHOD,
        "disclaimer": ESTIMATE_DISCLAIMER,
        "per_serving": True,
        "servings": servings,
        "matched_ingredients": matched,
        "unmatched_ingredients": unmatched,
        "coverage": round(len(matched) / counted, 2) if counted else 0.0,
    }
    if not matched:
        return {
            **labels,
            **dict.fromkeys(totals),
            "sodium_mg": None,
        }
    per = {k: round(v / servings, 1) for k, v in totals.items()}
    per["calories"] = round(totals["calories"] / servings)
    return {**labels, **per, "sodium_mg": round(sodium / servings)}
