#!/usr/bin/env python3
"""Minimal assert-based checks for tag_recipe.py — run directly: python3 test_tag_recipe.py"""

from tag_recipe import dedupe_fields, format_recipe_summary_block, _normalise_fields

a = {"film_mode": "Classic Chrome", "saturation": 2, "sharpness": 1}
b = {"film_mode": "Classic Chrome", "saturation": 2, "sharpness": 1}  # duplicate of a
c = {"film_mode": "Classic Negative", "saturation": -1}

deduped = dedupe_fields([a, b, c])
assert deduped == [a, c], deduped

block = format_recipe_summary_block({
    "film_mode": "Classic Chrome", "white_balance": "Kelvin",
    "wb_red": -1, "wb_blue": 4, "saturation": -1,
})
assert "Film Simulation: Classic Chrome" in block
assert "WB: Kelvin (R-1, B+4)" in block
assert "Sharpness: -" in block  # missing field renders as placeholder


# Acros shots: FilmMode tag has no B&W entries, so Saturation carries the
# film-mode signal instead and must not be scored as a numeric field.
acros = _normalise_fields({"FilmMode": "F0/Standard (Provia)", "Saturation": "Acros"})
assert acros["film_mode"] == "Acros", acros
assert "saturation" not in acros, acros

mono = _normalise_fields({"Saturation": "None (B&W)"})
assert mono["film_mode"] == "Monochrome", mono

# Ordinary color shots still parse Saturation as a number.
color = _normalise_fields({"FilmMode": "Classic Chrome", "Saturation": "+2 (high)"})
assert color["film_mode"] == "Classic Chrome", color
assert color["saturation"] == 2.0, color

print("ok")
