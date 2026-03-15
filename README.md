# fujifilm-recipe-tagger

Reads Fujifilm EXIF metadata from X-T30 II JPEGs, matches each photo against your film simulation recipes, and writes a `recipe:Name` IPTC keyword so the recipe name appears automatically as a tag when you upload to Flickr.

## How it works

The camera stores every film simulation setting in the JPEG MakerNotes at the time of capture. The script reads those fields, scores the photo against each recipe in `recipes.yaml` using a weighted match, and writes the winner as an IPTC keyword.

Matching uses a hard filter on Film Mode first (Classic Chrome, Classic Negative, etc.), then scores the remaining candidates on white balance, saturation, tone, colour chrome effect, and so on. Confidence is reported as the percentage of the recipe's fields that matched the photo.

## Requirements

```bash
sudo apt install libimage-exiftool-perl
pip install pyyaml click
```

## Usage

```bash
# Dry run — print matches without writing anything
python3 tag_recipe.py --dry-run *.JPG

# Write tagged copies alongside originals (photo_tagged.JPG)
python3 tag_recipe.py *.JPG

# Modify originals in place
python3 tag_recipe.py --in-place *.JPG

# Re-tag files that already have a recipe keyword
python3 tag_recipe.py --force *.JPG
```

## recipes.yaml

Define your recipes with the exact ExifTool field values. All fields except `film_mode` are optional — missing fields are skipped in scoring rather than penalised.

```yaml
recipes:
  - name: "Kodachrome64"
    film_mode: "Classic Chrome"
    saturation: 2
    sharpness: 1
    highlight_tone: 0
    shadow_tone: 0
    noise_reduction: -4
    clarity: 3
    color_chrome_effect: "Strong"
    color_chrome_fx_blue: "Weak"
    white_balance: "Daylight"
    wb_red: 2
    wb_blue: -5
```

`wb_red` and `wb_blue` are in camera menu units (−9 to +9). ExifTool's raw `White Balance Fine Tune` units are divided by 20 to get there.

Run `exiftool -FilmMode -WhiteBalance photo.JPG` on a known shot to confirm the exact string values your camera reports.

## Output

```
DSCF0209.JPG   → Kodachrome64         (confidence: 100%)
DSCF0135.JPG   → PacificBlues         (confidence: 100%)
DSCF0131.JPG   → Superia800           (confidence: 94%)
DSCF0146.JPG   → NO MATCH             (no recipe passed Film Mode filter)
```

Tagged files get an IPTC keyword in the form `recipe:Kodachrome64`, which Flickr picks up as a tag on upload.

## Notes

- Confidence below 75% (or when the runner-up scores within 25% of the winner) is flagged as LOW CONFIDENCE
- Clarity is not written to EXIF when Auto Bracketing is active — affected shots still match correctly but at slightly lower confidence
- The C1–C7 custom slot number is not stored in EXIF; matching is based entirely on the settings values
- Always work from original JPEGs off the SD card — apps that transfer photos (including some cloud services) can strip or convert metadata
