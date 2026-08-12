#!/usr/bin/env python3
"""
tag_recipe.py — Fujifilm recipe tagger

Reads Fujifilm EXIF metadata from X-T30 II JPEGs, matches each photo against
recipes defined in recipes.yaml, and writes the matched recipe name as an IPTC
Keyword tag so it appears automatically as a tag on Flickr upload.

Usage:
    python3 tag_recipe.py photo.jpg
    python3 tag_recipe.py --dry-run *.jpg
    python3 tag_recipe.py --in-place *.jpg
    python3 tag_recipe.py --recipes my_recipes.yaml *.jpg
    python3 tag_recipe.py --threshold 0.4 *.jpg
    python3 tag_recipe.py --force *.jpg    # re-tag already-tagged files
"""

import json
import re
import subprocess
import sys
from pathlib import Path

import click
import yaml

# ---------------------------------------------------------------------------
# ExifTool tags to request (no group prefix — gets decoded string values)
# ---------------------------------------------------------------------------
READ_TAGS = [
    "FilmMode", "WhiteBalance", "WhiteBalanceFineTune",
    "Saturation", "MakerNotes:Sharpness", "HighlightTone", "ShadowTone",
    "NoiseReduction", "Clarity", "ColorChromeEffect", "ColorChromeFXBlue",
    "DevelopmentDynamicRange", "GrainEffectRoughness",
    "Make", "MIMEType", "IPTC:Keywords",
]

# ---------------------------------------------------------------------------
# Field weights used for scoring after the Film Mode hard filter
# ---------------------------------------------------------------------------
WEIGHTS = {
    "white_balance":        3.0,
    "wb_red":               2.0,
    "wb_blue":              2.0,
    "saturation":           2.0,
    "color_chrome_effect":  2.0,
    "color_chrome_fx_blue": 2.0,
    "highlight_tone":       1.5,
    "shadow_tone":          1.5,
    "noise_reduction":      1.0,
    "sharpness":            1.0,
}

STRING_FIELDS = {
    "film_mode", "color_chrome_effect", "color_chrome_fx_blue",
    "white_balance", "grain_roughness",
}

_NUMERIC_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")
_WB_FINE_TUNE_RE = re.compile(r"Red\s*([+-]?\d+),\s*Blue\s*([+-]?\d+)", re.IGNORECASE)

# ExifTool's FilmMode tag has no entries for Acros/Monochrome/Sepia — Fujifilm
# encodes those film simulations inside the Saturation tag instead. When
# Saturation holds one of these strings, it's a film-mode signal, not an
# intensity value, so it overrides film_mode and is excluded from scoring.
_MONOCHROME_FILM_MODES = {
    "acros":               "Acros",
    "acros red filter":    "Acros Red Filter",
    "acros yellow filter": "Acros Yellow Filter",
    "acros green filter":  "Acros Green Filter",
    "none (b&w)":          "Monochrome",
    "b&w red filter":      "Monochrome Red Filter",
    "b&w yellow filter":   "Monochrome Yellow Filter",
    "b&w green filter":    "Monochrome Green Filter",
    "b&w sepia":           "Sepia",
}


# ---------------------------------------------------------------------------
# Normalisation helpers
# ---------------------------------------------------------------------------

def _parse_numeric(raw) -> float | None:
    """Extract the first signed numeric value from a string like '+2 (high)'."""
    m = _NUMERIC_RE.search(str(raw))
    return float(m.group(1)) if m else None


def raw_wb_to_recipe(raw_value: int) -> int:
    """Convert raw WB sensor unit (±180) to recipe unit (±9).

    The conversion factor of 20 is empirical — verify against known photos
    and adjust if WB matching is consistently off (try 18 or 22).
    """
    return round(raw_value / 20)


def _normalise_fields(raw: dict) -> dict:
    """Convert raw exiftool JSON output into the normalised field dict for scoring."""
    fields = {}

    def get(key):
        return raw.get(key)

    # Film mode
    if (v := get("FilmMode")) is not None:
        fields["film_mode"] = str(v).strip()

    # Saturation: either a numeric color intensity, or (for Acros/Monochrome/
    # Sepia) the actual film-mode indicator — see _MONOCHROME_FILM_MODES.
    if (v := get("Saturation")) is not None:
        mono_mode = _MONOCHROME_FILM_MODES.get(str(v).strip().lower())
        if mono_mode:
            fields["film_mode"] = mono_mode
        else:
            parsed = _parse_numeric(v)
            if parsed is not None:
                fields["saturation"] = parsed

    # White balance (string)
    if (v := get("WhiteBalance")) is not None:
        fields["white_balance"] = str(v).strip()

    # WB fine tune → wb_red, wb_blue
    if (v := get("WhiteBalanceFineTune")) is not None:
        m = _WB_FINE_TUNE_RE.search(str(v))
        if m:
            fields["wb_red"]  = raw_wb_to_recipe(int(m.group(1)))
            fields["wb_blue"] = raw_wb_to_recipe(int(m.group(2)))

    # Numeric tone/quality fields
    for exif_key, field_name in [
        ("HighlightTone",         "highlight_tone"),
        ("ShadowTone",            "shadow_tone"),
        ("NoiseReduction",        "noise_reduction"),
        ("Clarity",               "clarity"),
        ("DevelopmentDynamicRange", "dynamic_range"),
    ]:
        if (v := get(exif_key)) is not None:
            parsed = _parse_numeric(v)
            if parsed is not None:
                fields[field_name] = parsed

    # Sharpness — from MakerNotes:Sharpness, e.g. "+1 (medium hard)"
    if (v := get("Sharpness")) is not None:
        parsed = _parse_numeric(v)
        if parsed is not None:
            fields["sharpness"] = parsed

    # String fields
    for exif_key, field_name in [
        ("ColorChromeEffect",    "color_chrome_effect"),
        ("ColorChromeFXBlue",    "color_chrome_fx_blue"),
        ("GrainEffectRoughness", "grain_roughness"),
    ]:
        if (v := get(exif_key)) is not None:
            fields[field_name] = str(v).strip()

    return fields


SUMMARY_FIELD_LABELS = [
    ("film_mode",            "Film Simulation"),
    ("grain_roughness",      "Grain"),
    ("color_chrome_effect",  "CCFX"),
    ("color_chrome_fx_blue", "CCFX Blue"),
    ("white_balance",        "WB"),
    ("dynamic_range",        "DR"),
    ("highlight_tone",       "Highlight"),
    ("shadow_tone",          "Shadow"),
    ("saturation",           "Color"),
    ("sharpness",            "Sharpness"),
]


def dedupe_fields(field_dicts: list[dict]) -> list[dict]:
    """Collapse a list of field dicts to unique settings, preserving first-seen order."""
    seen = {}
    for f in field_dicts:
        key = tuple(sorted(f.items()))
        seen.setdefault(key, f)
    return list(seen.values())


def format_recipe_summary_block(fields: dict) -> str:
    """Format photo settings as a recipe-shaped block using the requested field labels."""
    lines = []
    for key, label in SUMMARY_FIELD_LABELS:
        val = fields.get(key)
        if key == "white_balance" and val is not None:
            wb_red, wb_blue = fields.get("wb_red"), fields.get("wb_blue")
            if wb_red is not None and wb_blue is not None:
                val = f"{val} (R{wb_red:+g}, B{wb_blue:+g})"
        lines.append(f"    {label}: {val if val is not None else '-'}")
    return "\n".join(lines)


def _format_recipe_parameters(photo_fields: dict) -> str:
    """Format extracted photo settings as a copy-friendly YAML block."""
    if not photo_fields:
        return "    (no recipe parameters found in EXIF)"

    rendered = yaml.safe_dump(
        photo_fields,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
    ).rstrip()
    return "\n".join(f"    {line}" for line in rendered.splitlines())


# ---------------------------------------------------------------------------
# Matching logic
# ---------------------------------------------------------------------------

def _score_recipe(photo: dict, recipe: dict) -> tuple[float, float]:
    """Return (score, max_possible) for the recipe against the photo fields.

    max_possible is the sum of weights for fields defined in both the recipe
    and the photo — i.e. the highest score this recipe could achieve for this photo.
    """
    total = 0.0
    max_possible = 0.0
    for field, weight in WEIGHTS.items():
        recipe_val = recipe.get(field)
        photo_val  = photo.get(field)
        if recipe_val is None or photo_val is None:
            continue
        max_possible += weight
        if field in STRING_FIELDS:
            total += weight if str(photo_val).strip() == str(recipe_val).strip() else 0.0
        else:
            total += weight * max(0.0, 1.0 - abs(float(photo_val) - float(recipe_val)) / 2.0)
    return total, max_possible


def match_recipe(photo_fields: dict, recipes: list, threshold: float) -> dict:
    film_mode  = photo_fields.get("film_mode")
    candidates = [r for r in recipes if r.get("film_mode") == film_mode]

    if not candidates:
        return {"status": "no_match", "recipe": None, "confidence": None,
                "top_score": 0.0, "top_name": None}

    scored = [(r["name"], *_score_recipe(photo_fields, r)) for r in candidates]
    # scored entries: (name, score, max_possible)
    scored.sort(key=lambda x: x[1], reverse=True)

    best_name, best_score, best_max = scored[0]
    second_score = scored[1][1] if len(scored) > 1 else 0.0

    if best_score == 0.0:
        return {"status": "no_match", "recipe": None, "confidence": None,
                "top_score": 0.0, "top_name": best_name}

    if len(scored) > 1 and scored[0][1] == scored[1][1]:
        return {"status": "ambiguous", "recipe": best_name, "confidence": 0.0,
                "top_score": best_score, "top_name": best_name}

    # Confidence = how much of the achievable score the winner actually got.
    # This reads naturally as "X% of the recipe's fields matched the photo."
    confidence = best_score / best_max if best_max > 0 else 0.0

    # Separately flag if the runner-up is suspiciously close (within 25% of winner).
    ambiguous_gap = (best_score - second_score) / best_score < 0.25 if len(scored) > 1 else False

    if confidence < threshold:
        return {"status": "low_confidence", "recipe": best_name,
                "confidence": confidence, "top_score": best_score,
                "top_name": best_name}

    if ambiguous_gap:
        return {"status": "low_confidence", "recipe": best_name,
                "confidence": confidence, "top_score": best_score,
                "top_name": best_name}

    return {"status": "match", "recipe": best_name, "confidence": confidence,
            "top_score": best_score, "top_name": best_name}


# ---------------------------------------------------------------------------
# ExifTool subprocess helpers
# ---------------------------------------------------------------------------

def _read_exif_batch(filepaths: list[str]) -> dict[str, dict]:
    """Read all relevant tags from multiple files in one exiftool call."""
    tag_args = [f"-{t}" for t in READ_TAGS]
    cmd = ["exiftool", "-j"] + tag_args + list(filepaths)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode not in (0, 1):  # 1 = minor warnings, still valid
        raise RuntimeError(proc.stderr.strip())
    try:
        records = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}
    return {r["SourceFile"]: r for r in records}


def _is_fujifilm_jpeg(raw: dict) -> bool:
    make = str(raw.get("Make") or "").lower()
    mime = str(raw.get("MIMEType") or "").lower()
    return "fujifilm" in make and "jpeg" in mime


def _existing_recipe_keyword(raw: dict) -> str | None:
    keywords = raw.get("IPTC:Keywords") or []
    if isinstance(keywords, str):
        keywords = [keywords]
    for kw in keywords:
        if str(kw).startswith("recipe:"):
            return str(kw)
    return None


def _write_recipe_tag(filepath: str, recipe_name: str, in_place: bool) -> None:
    tag_value = f"recipe:{recipe_name}"
    cmd = ["exiftool", "-P", f"-IPTC:Keywords+={tag_value}"]
    if in_place:
        cmd.append("-overwrite_original_in_place")
    else:
        p = Path(filepath)
        out_path = str(p.with_stem(p.stem + "_tagged"))
        cmd += ["-o", out_path]
    cmd.append(filepath)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip())


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

@click.command()
@click.argument("files", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--recipes", "recipes_path", default="recipes.yaml", show_default=True,
              help="Path to recipes YAML file.")
@click.option("--dry-run", is_flag=True, help="Print matches without writing anything.")
@click.option("--in-place", is_flag=True,
              help="Modify originals (exiftool auto-creates .jpg_original backup).")
@click.option("--threshold", default=0.75, show_default=True, type=float,
              help="Confidence threshold below which a match is flagged LOW CONFIDENCE.")
@click.option("--force", is_flag=True,
              help="Re-tag files that already have a recipe:* keyword.")
def main(files, recipes_path, dry_run, in_place, threshold, force):
    """Match Fujifilm JPEG files against film simulation recipes and write IPTC keywords."""

    try:
        with open(recipes_path) as f:
            data = yaml.safe_load(f)
        recipes = data["recipes"]
    except (FileNotFoundError, KeyError) as e:
        click.echo(f"ERROR: Could not load recipes from {recipes_path}: {e}", err=True)
        sys.exit(1)

    # Separate JPEGs from unsupported formats up front
    jpeg_files = []
    other_files = []
    for fp in files:
        if Path(fp).suffix.lower() in (".jpg", ".jpeg"):
            jpeg_files.append(fp)
        else:
            other_files.append(fp)

    col_width = max(len(Path(fp).name) for fp in files) + 2

    # Print non-JPEG skips immediately
    for fp in other_files:
        click.echo(f"{Path(fp).name.ljust(col_width)} → SKIPPED            (unsupported format)")

    if not jpeg_files:
        return

    # Read all EXIF in one batch call
    try:
        exif_batch = _read_exif_batch(jpeg_files)
    except RuntimeError as e:
        click.echo(f"ERROR: exiftool failed: {e}", err=True)
        sys.exit(1)

    unmatched_fields = []  # photo_fields for anything that wasn't a 100% match

    for filepath in jpeg_files:
        name  = Path(filepath).name
        label = name.ljust(col_width)
        raw   = exif_batch.get(filepath) or exif_batch.get(str(Path(filepath).resolve())) or {}

        if not _is_fujifilm_jpeg(raw):
            click.echo(f"{label} → SKIPPED            (not a Fujifilm JPEG)")
            continue

        existing = _existing_recipe_keyword(raw)
        if existing and not force:
            click.echo(f"{label} → SKIPPED            (already tagged: {existing}  — use --force to retag)")
            continue

        photo_fields = _normalise_fields(raw)
        result = match_recipe(photo_fields, recipes, threshold)

        status    = result["status"]
        conf      = result["confidence"]
        rec_name  = result["recipe"]
        top_score = result["top_score"]
        top_name  = result["top_name"]

        if status == "no_match":
            if top_name:
                click.echo(f"{label} → NO MATCH           (top candidate: {top_name}, score: {top_score:.2f})")
            else:
                click.echo(f"{label} → NO MATCH           (no recipe passed Film Mode filter)")
            film_simulation = photo_fields.get("film_mode", "(not found in EXIF)")
            click.echo(f"  Film simulation: {film_simulation}")
            click.echo("  Recipe parameters:")
            click.echo(_format_recipe_parameters(photo_fields))
            unmatched_fields.append(photo_fields)
            continue

        if status == "ambiguous":
            click.echo(f"{label} → {rec_name:<20} (score: {top_score:.2f} ⚠ AMBIGUOUS)")
        elif status == "low_confidence":
            pct = int(conf * 100)
            click.echo(f"{label} → {rec_name:<20} (confidence: {pct}% ⚠ LOW)")
        else:
            pct = int(conf * 100)
            click.echo(f"{label} → {rec_name:<20} (confidence: {pct}%)")

        if conf is None or conf < 1.0:
            unmatched_fields.append(photo_fields)

        if not dry_run:
            try:
                _write_recipe_tag(filepath, rec_name, in_place)
            except Exception as exc:
                click.echo(f"  ERROR writing tag to {name}: {exc}", err=True)

    if unmatched_fields:
        click.echo()
        click.echo("Settings for photos without a 100% recipe match (unique combos):")
        for fields in dedupe_fields(unmatched_fields):
            click.echo()
            click.echo(format_recipe_summary_block(fields))


if __name__ == "__main__":
    main()
