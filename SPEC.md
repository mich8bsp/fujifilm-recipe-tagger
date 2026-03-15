# Recipe Tagger — Implementation Spec

## Overview

A CLI tool that reads Fujifilm EXIF metadata from X-T30 II JPEGs, matches each photo against a set of user-defined recipes, and writes the matched recipe name as an IPTC Keyword tag so it appears automatically as a tag on Flickr upload.

---

## Dependencies

- `exiftool` (system package: `sudo apt install libimage-exiftool-perl`)
- `pyexiftool` (Python: `pip install pyexiftool`)
- `pyyaml` (Python: `pip install pyyaml`)
- `click` (Python: `pip install click`)

---

## File Structure

```
recipe-tagger/
├── SPEC.md           ← this file
├── recipes.yaml      ← user-defined recipe definitions
├── tag_recipe.py     ← main script
└── README.md
```

---

## `recipes.yaml` Format

Each entry defines the expected values for every matchable EXIF field. Fields that are not relevant (e.g. grain size when grain is off) can be omitted — the scorer skips missing fields rather than penalising them.

```yaml
recipes:
  - name: "Kodachrome64"
    film_mode: "Provia"           # base simulation name as reported by ExifTool
    saturation: 2                 # numeric only, see Field Normalisation below
    sharpness: 0
    highlight_tone: -2
    shadow_tone: 0
    noise_reduction: -4
    clarity: 0
    color_chrome_effect: "Off"
    color_chrome_fx_blue: "Off"
    white_balance: "Daylight"
    wb_red: 0                     # in recipe units (-9 to +9), see WB conversion below
    wb_blue: 0
    dynamic_range: 100
    grain_roughness: "Off"

  - name: "Superia800"
    film_mode: "Eterna"
    saturation: 0
    sharpness: -1
    highlight_tone: -1
    shadow_tone: 0
    noise_reduction: -4
    clarity: 0
    color_chrome_effect: "Off"
    color_chrome_fx_blue: "Off"
    white_balance: "Auto"
    wb_red: 0
    wb_blue: 0
    dynamic_range: 400
    grain_roughness: "Off"

  # Add remaining recipes following the same pattern
```

---

## EXIF Fields Used for Matching

These are the fields confirmed present in X-T30 II JPEG MakerNotes, as returned by ExifTool:

| ExifTool Field Name         | Example Raw Value          | Normalised |
|-----------------------------|----------------------------|------------|
| `Film Mode`                 | `Classic Chrome`           | string     |
| `Saturation`                | `+2 (high)`                | `2`        |
| `Sharpness`                 | `+1 (medium hard)`         | `1`        |
| `Shadow Tone`               | `0 (normal)`               | `0`        |
| `Highlight Tone`            | `-2 (low)`                 | `-2`       |
| `Noise Reduction`           | `-4 (weakest)`             | `-4`       |
| `Clarity`                   | `3`                        | `3`        |
| `Color Chrome Effect`       | `Strong`                   | `"Strong"` |
| `Color Chrome FX Blue`      | `Weak`                     | `"Weak"`   |
| `White Balance`             | `Daylight`                 | string     |
| `White Balance Fine Tune`   | `Red +40, Blue -100`       | see below  |
| `Development Dynamic Range` | `100`                      | `100`      |
| `Grain Effect Roughness`    | `Off`                      | `"Off"`    |

---

## Field Normalisation

### Numeric fields
Strip the leading sign and any trailing descriptive text. Extract only the integer:
- `+2 (high)` → `2`
- `-4 (weakest)` → `-4`
- `0 (normal)` → `0`
- `+1 (medium hard)` → `1`

Use a regex: `r'([+-]?\d+)'` and take the first capture group.

### String fields
Use as-is after stripping whitespace: `Strong`, `Weak`, `Off`, `Daylight`, `Auto`, `Classic Chrome`, etc.

### White Balance Fine Tune
ExifTool returns this as `Red +40, Blue -100` in raw sensor units (internal scale ±180 mapped to ±9 recipe steps).

Conversion formula:
```python
def raw_wb_to_recipe(raw_value: int) -> int:
    """Convert raw WB sensor unit to recipe unit (-9 to +9)."""
    return round(raw_value / 20)
```

Examples:
- `Red +40` → `+2`
- `Blue -100` → `-5`
- `Red +0` → `0`

**This conversion factor (20) is empirical and may need tuning.** Verify with known photos before relying on WB matching. Parse the string with a regex: `r'Red ([+-]?\d+), Blue ([+-]?\d+)'`.

---

## Matching Logic

### Step 1 — Hard filter on Film Mode
If the photo's `Film Mode` does not exactly match a recipe's `film_mode`, that recipe is **disqualified entirely** regardless of all other fields. This is the most reliable discriminator and handles the case of multiple recipes sharing the same base simulation as separate groups.

### Step 2 — Score remaining candidates
For each non-disqualified recipe, compute a weighted score by comparing the photo's normalised field values against the recipe's expected values:

**Numeric fields:** score contribution = `weight × max(0, 1 - abs(photo_val - recipe_val) / 2)`
- Exact match → full weight
- Off by 1 → half weight
- Off by ≥ 2 → zero

**String fields:** score contribution = `weight` if exact match, else `0`

**Skip** any field not defined in the recipe entry (treat as neutral).

### Field Weights

```python
WEIGHTS = {
    "white_balance":         3.0,
    "wb_red":                2.0,
    "wb_blue":               2.0,
    "saturation":            2.0,
    "color_chrome_effect":   2.0,
    "color_chrome_fx_blue":  2.0,
    "highlight_tone":        1.5,
    "shadow_tone":           1.5,
    "noise_reduction":       1.0,
    "clarity":               1.0,
    "sharpness":             1.0,
    "dynamic_range":         1.0,
    "grain_roughness":       1.0,
}
```

### Step 3 — Pick winner and compute confidence
- Winner = recipe with highest score
- Confidence = `(winner_score - second_place_score) / winner_score`
- If confidence < 0.3 (configurable via `--threshold`), flag match as **LOW CONFIDENCE**
- If no recipe passes the Film Mode filter, report **NO MATCH**

---

## Output Behaviour

### IPTC Keyword written
Format: `recipe:RecipeName` (e.g. `recipe:Kodachrome64`)

- Appends to existing keywords — does not overwrite or remove existing tags
- Flickr reads IPTC Keywords on upload and converts them directly into photo tags

### Terminal output (one line per file)
```
photo.jpg          → Kodachrome64       (confidence: 94%)
photo2.jpg         → PacificBlues       (confidence: 61% ⚠ LOW)
photo3.jpg         → NO MATCH           (top candidate: Superia800, score: 0.41)
photo4.jpg         → SKIPPED            (not a Fujifilm JPEG)
```

### Output files
- Default: writes tagged copy as `photo_tagged.jpg` alongside the original
- `--in-place`: modifies the original (ExifTool auto-creates `photo.jpg_original` backup)

---

## CLI Interface

```bash
# Tag one file (writes copy by default)
python tag_recipe.py photo.jpg

# Tag multiple files / glob
python tag_recipe.py *.jpg

# Modify originals in place
python tag_recipe.py --in-place *.jpg

# Custom recipes file
python tag_recipe.py --recipes my_recipes.yaml *.jpg

# Dry run — print matches without writing anything
python tag_recipe.py --dry-run *.jpg

# Adjust confidence threshold
python tag_recipe.py --threshold 0.4 *.jpg
```

---

## ExifTool Write Command

Use `pyexiftool` to append the keyword without clobbering existing ones:

```python
with exiftool.ExifToolHelper() as et:
    et.set_tags(
        filepath,
        {"IPTC:Keywords": f"recipe:{recipe_name}"},
        params=["-P", "-overwrite_original_in_place"]
    )
```

Note: ExifTool appends to Keywords by default when using `-Keywords+=` but the pyexiftool API may require using the `+=` operator syntax. Verify behaviour on a test file first.

---

## Edge Cases

| Situation | Behaviour |
|---|---|
| Non-Fujifilm JPEG | Skip with `SKIPPED (not a Fujifilm JPEG)` |
| WebP, PNG, or other format | Skip with `SKIPPED (unsupported format)` |
| Missing individual EXIF field | Skip that field in scoring, do not crash |
| Photo already has `recipe:*` keyword | Warn and skip unless `--force` flag is passed |
| File permission error | Print error, continue to next file |
| No recipes pass Film Mode filter | Report `NO MATCH` |
| All recipes tied (score identical) | Report lowest-index recipe with `⚠ AMBIGUOUS` warning |

---

## Verification Plan

Before running on real photos:

1. Take 3–5 shots you know the recipe for (e.g. shoot right after a deliberate slot switch, or use the phone-snap trick)
2. Run with `--dry-run` and verify the matches are correct
3. If WB matching is wrong, adjust the conversion factor in `raw_wb_to_recipe()` (try `22` or `18` if `20` is off)
4. If two similar recipes are being confused (e.g. two Classic Chromes), check which fields differ between them and increase their weights

---

## Known Limitations

- The X-T30 II does **not** save the C1–C7 slot number in EXIF — matching is entirely based on settings values
- WB Fine Tune conversion from raw sensor units to recipe units is empirical; verify before relying on it
- If two recipes have identical settings (e.g. you cloned a recipe and only changed one field), matching will be ambiguous for photos where that field doesn't differ
- Photos transferred via apps that strip metadata (confirmed: Claude web interface converts to WebP and loses all EXIF) will not be matchable — always work from original JPEGs off the SD card
