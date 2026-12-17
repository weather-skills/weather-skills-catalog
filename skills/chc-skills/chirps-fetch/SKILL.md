---
name: chirps-fetch
description: "Fetch CHIRPS v3 daily rainfall (0.05° land grid, 60°S–60°N, 1998 to a few days ago) for a date range and optional region straight from the CHC data server (data.chc.ucsb.edu), as a weather-skills Zarr: the validated final sat record, with the preliminary product for the days after it. Use when a task asks for CHIRPS from CHC itself."
license: MIT
compatibility: Requires Python 3.12 and uv. Reads public GeoTIFFs from https://data.chc.ucsb.edu/products/CHIRPS/v3.0/daily/ over HTTPS (rasterio); no credentials required.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py *)
metadata:
  catalog-group: fetchers
  variables: "precip"
---

# chirps-fetch

Writes CHIRPS v3.0 daily precipitation from CHC's own files: the final `sat` record (pentad totals spread over days with IMERG timing) through its last published day, then the preliminary product for the days after it.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --start-time YYYY-MM-DD --end-time YYYY-MM-DD [--bbox N/W/S/E] -o OUT.zarr
# Latest published day (no download)
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --probe-latest
```

### Arguments
- `--start-time`, `--end-time` — inclusive date range. A start before 1998-01-01 exits 2.
- `--bbox` — `N/W/S/E` decimal degrees; keeps cells whose centres are inside, edges inclusive. A box crossing 180° exits 2. Omit for the full grid.
- `--probe-latest` — print the latest published day (`YYYY-MM-DD`) on stdout and exit. Takes no value. stderr names the product, e.g. `latest=2026-11-25 (preliminary; final through 2026-10-31)`.
- `--workers` — days read at once (default 4).
- `--output`, `-o` — output Zarr, overwritten.

### Output
- `precip` in `mm day-1`, dims `(time, latitude, longitude)`, latitude ascending, float32. Oceans are NaN.
- Each `time` is the UTC day the value is labelled with. Cell centres sit at odd multiples of 0.025°.
- `weather_skills_source=chirps`, `retrieved_from` the CHC base URL, `data_interval` `1 day`.
- `chirps_products` names the product behind each day range, e.g. `final 2026-10-01..2026-10-31, preliminary 2026-11-01..2026-12-10`; stderr prints the same. A plot spec reads it as `std.extVar('inputs').NAME.attrs.chirps_products`, NAME being the input's `-i FILE=NAME` name.

### Notes
- Final days end about a month back; preliminary days run to 2–7 days ago (published 2 days after each pentad ending on the 5th, 10th, 15th, 20th, 25th and last day of the month). For "the last N days", run `--probe-latest` and end the window on that day.
- An `--end-time` past the latest day writes the days available and warns on stderr. A start after it exits 2. A day that cannot be read inside the range exits 1; missing days are never filled.
- Each day reads only the bbox's rows and columns from CHC's file, so a country takes well under a second a day; without `--bbox` each day is the whole 7200 × 2400 grid.
- Daily CHIRPS is a pentad total spread over days, not an independent daily observation; prefer pentad or longer totals where the analysis allows.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --start-time 2026-09-01 --end-time 2026-09-30 \
  --bbox 5.5/33.5/-5/42.5 -o chirps_kenya_sep.zarr
```
Writes 30 daily CHIRPS rainfall fields over Kenya for September 2026.
