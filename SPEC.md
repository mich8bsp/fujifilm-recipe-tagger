# Recipe Tagger — Implementation Spec

## Overview

A CLI tool that reads Fujifilm EXIF metadata from X-T30 II JPEGs, matches each photo against a set of user-defined recipes, and writes the matched recipe name as an IPTC Keyword tag so it appears automatically as a tag on Flickr upload.

---

## Dependencies

- `exiftool` (system package: `sudo apt install libimage-exiftool-perl`)
- `pyyaml` (Python: `pip install pyyaml`)
- `click` (Python: `pip install click`)

Note: `pyexiftool` is **not** used. ExifTool is invoked directly via `subprocess` because `pyexiftool` returns raw numeric MakerNotes values rather than decoded strings, making field matching impossible without a lookup table.

---

## File Structure

```
recipe-tagger/
├── SPEC.md           ← this file
├── recipes.yaml      ← user-defined recipe definitions
├── tag_recipe.py     ← main script
└── examples/         ← sample JPEGs for testing
```

---

## `recipes.yaml` Format

Each entry defines the expected values for every matchable EXIF field. Fields that are not relevant can be omitted — the scorer skips missing fields rather than penalising them.

```yaml
recipes:
  - name: "Kodachrome64"
    film_mode: "Classic Chrome"    # exact string as reported by ExifTool
    saturation: 2                  # numeric only, see Field Normalisation below
    sharpness: 1
    highlight_tone: 0
    shadow_tone: 0
    noise_reduction: -4
    clarity: 3
    color_chrome_effect: "Strong"
    color_chrome_fx_blue: "Weak"
    white_balance: "Daylight"
    wb_red: 2                      # in recipe units (-9 to +9), see WB conversion below
    wb_blue: -5
```

`dynamic_range` and `grain_roughness` are intentionally excluded — they are unreliable discriminators (DR varies with scene when set to Auto; grain is not used) and are not scored.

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
| `Clarity`                   | `-3`                       | `-3`       |
| `Color Chrome Effect`       | `Strong`                   | `"Strong"` |
| `Color Chrome FX Blue`      | `Weak`                     | `"Weak"`   |
| `White Balance`             | `Daylight`                 | string     |
| `White Balance Fine Tune`   | `Red -20, Blue -60`        | see below  |

### ExifTool field name notes

- `Sharpness` must be requested with group prefix as `MakerNotes:Sharpness` to get the decoded MakerNotes value (e.g. `+1 (medium hard)`). Without the group prefix, ExifTool returns the coarse standard EXIF field (`Soft`/`Normal`/`Hard`) instead.
- `Film Mode` for Classic Negative simulation returns `"Classic Negative"` (not `"Classic Neg."`).
- `White Balance` for custom Kelvin temperatures returns `"Kelvin"` (not `"Color Temp."`).

---

## Field Normalisation

### Numeric fields
Extract the first signed number including optional decimal (for half-stop values like `-1.5`):

- `+2 (high)` → `2`
- `-4 (weakest)` → `-4`
- `0 (normal)` → `0`
- `+1 (medium hard)` → `1`

Use a regex: `r'([+-]?\d+(?:\.\d+)?)'` and take the first capture group.

### String fields
Use as-is after stripping whitespace: `Strong`, `Weak`, `Off`, `Daylight`, `Auto`, `Kelvin`, `Classic Chrome`, `Classic Negative`, etc.

### White Balance Fine Tune
ExifTool returns this as `Red -20, Blue -60` in raw sensor units (internal scale ±180 mapped to ±9 recipe steps).

Conversion formula:
```python
def raw_wb_to_recipe(raw_value: int) -> int:
    """Convert raw WB sensor unit to recipe unit (-9 to +9)."""
    return round(raw_value / 20)
```

Examples:
- `Red +40` → `+2`
- `Blue -100` → `-5`
- `Red -20` → `-1`

**This conversion factor (20) is empirical and may need tuning.** Verify with known photos before relying on WB matching. Parse the string with a regex: `r'Red\s*([+-]?\d+),\s*Blue\s*([+-]?\d+)'` (case-insensitive).

---

## Matching Logic

### Step 1 — Hard filter on Film Mode
If the photo's `Film Mode` does not exactly match a recipe's `film_mode`, that recipe is **disqualified entirely** regardless of all other fields.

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
    "white_balance":        3.0,
    "wb_red":               2.0,
    "wb_blue":              2.0,
    "saturation":           2.0,
    "color_chrome_effect":  2.0,
    "color_chrome_fx_blue": 2.0,
    "highlight_tone":       1.5,
    "shadow_tone":          1.5,
    "noise_reduction":      1.0,
    "clarity":              1.0,
    "sharpness":            1.0,
}
```

### Step 3 — Pick winner and compute confidence

- Winner = recipe with highest score
- `max_possible` = sum of weights for fields defined in both the winning recipe and the photo
- Confidence = `winner_score / max_possible` — the fraction of the recipe's comparable fields that matched
- If confidence < 0.75 (configurable via `--threshold`), flag match as **LOW CONFIDENCE**
- If the runner-up scores within 25% of the winner (`(winner - 2nd) / winner < 0.25`), also flag as **LOW CONFIDENCE**
- If no recipe passes the Film Mode filter, report **NO MATCH**

---

## Output Behaviour

### IPTC Keyword written
Format: `recipe:RecipeName` (e.g. `recipe:Kodachrome64`)

- Appends to existing keywords — does not overwrite or remove existing tags
- Flickr reads IPTC Keywords on upload and converts them directly into photo tags

### Terminal output (one line per file)
```
photo.jpg          → Kodachrome64       (confidence: 100%)
photo2.jpg         → PacificBlues       (confidence: 94% ⚠ LOW)
photo3.jpg         → NO MATCH           (top candidate: Superia800, score: 0.41)
photo4.jpg         → SKIPPED            (not a Fujifilm JPEG)
```

### Output files
- Default: writes tagged copy as `photo_tagged.jpg` alongside the original
- `--in-place`: modifies the original (ExifTool auto-creates `photo_original.jpg` backup)

---

## CLI Interface

```bash
# Tag one file (writes copy by default)
python3 tag_recipe.py photo.jpg

# Tag multiple files / glob
python3 tag_recipe.py *.jpg

# Modify originals in place
python3 tag_recipe.py --in-place *.jpg

# Custom recipes file
python3 tag_recipe.py --recipes my_recipes.yaml *.jpg

# Dry run — print matches without writing anything
python3 tag_recipe.py --dry-run *.jpg

# Adjust confidence threshold
python3 tag_recipe.py --threshold 0.6 *.jpg

# Force re-tag files that already have a recipe:* keyword
python3 tag_recipe.py --force *.jpg
```

---

## ExifTool Read Command

All fields are read in a single subprocess call to minimise overhead:

```python
subprocess.run(
    ["exiftool", "-j",
     "-FilmMode", "-WhiteBalance", "-WhiteBalanceFineTune",
     "-Saturation", "-MakerNotes:Sharpness", "-HighlightTone", "-ShadowTone",
     "-NoiseReduction", "-Clarity", "-ColorChromeEffect", "-ColorChromeFXBlue",
     "-Make", "-MIMEType", "-IPTC:Keywords",
     *filepaths],
    capture_output=True, text=True
)
```

Note: `MakerNotes:Sharpness` is requested with the group prefix to get the decoded value; all other fields return decoded strings without a group prefix.

## ExifTool Write Command

Keywords are appended using `+=` syntax so existing keywords are preserved:

```bash
exiftool -P -IPTC:Keywords+=recipe:RecipeName [-overwrite_original_in_place | -o outfile.jpg] infile.jpg
```

In Python:
```python
cmd = ["exiftool", "-P", f"-IPTC:Keywords+={tag_value}"]
if in_place:
    cmd.append("-overwrite_original_in_place")
else:
    cmd += ["-o", out_path]   # note: -o and path must be separate arguments
cmd.append(filepath)
subprocess.run(cmd, ...)
```

---

## Edge Cases

| Situation | Behaviour |
|---|---|
| Non-Fujifilm JPEG | Skip with `SKIPPED (not a Fujifilm JPEG)` |
| WebP, PNG, or other format | Skip with `SKIPPED (unsupported format)` |
| Missing individual EXIF field | Skip that field in scoring, do not crash |
| Photo already has `recipe:*` keyword | Skip with warning unless `--force` flag is passed |
| File permission error | Print error, continue to next file |
| No recipes pass Film Mode filter | Report `NO MATCH` |
| All recipes tied (score identical) | Report lowest-index recipe with `⚠ AMBIGUOUS` warning |

---

## Verification Plan

1. Place known-recipe photos in `examples/`
2. Run `--dry-run` and verify matches are correct
3. If WB matching is wrong, adjust the conversion factor in `raw_wb_to_recipe()` (try `22` or `18` if `20` is off)
4. If two similar recipes are being confused, check which fields differ between them and consider increasing their weights

---

## Known Limitations

- The X-T30 II does **not** save the C1–C7 slot number in EXIF — matching is entirely based on settings values
- WB Fine Tune conversion from raw sensor units to recipe units is empirical; verify before relying on it
- If two recipes have identical settings, matching will be ambiguous for photos where the differing field is absent from EXIF
- Clarity is **not written to EXIF** when Auto Bracketing is active — affected shots will match with slightly lower confidence but still correctly
- Photos transferred via apps that strip metadata (confirmed: Claude web interface converts to WebP and loses all EXIF) will not be matchable — always work from original JPEGs off the SD card
