---
name: tahmo-fetch
description: "Fetch TAHMO weather-station observations of any variable (rainfall, temperature, humidity, pressure, radiation, logger battery, ...) as 5-minute records, or as complete-day daily values (rainfall, mean, max and min temperature, humidity, pressure) with --daily, from the Trans-African Hydro-Meteorological Observatory network, for chosen station ids or every station in a lat/lon box (2015 to present), as a weather-skills station Zarr. Can also list the stations in a box, or read Sheerwater's historical QC'd daily TAHMO rainfall (2015-2025) from private GCS, per station with --gold-stations or as 0.25° cell means with --gridded. Needs TAHMO credentials (station mode) or Google Cloud credentials (--gold-stations, --gridded). Use when a task needs in-situ station data in Africa, for example to compare against gridded satellite or forecast data."
license: MIT
compatibility: Requires Python 3.12 and uv. Installs the TAHMO Python SDK from GitHub (git+https://github.com/rhiza-research/tahmo-api). Station mode needs TAHMO_API_USERNAME and TAHMO_API_PASSWORD; --gold-stations and --gridded need read access to gs://sheerwater-datalake/hindcasts via GCLOUD_SERVICE_CREDENTIALS (service-account JSON contents) or GOOGLE_APPLICATION_CREDENTIALS (path to that JSON).
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py *)
metadata:
  version: "0.1.6"
  catalog-group: fetchers
  variables: "precip temperature tmax tmin humidity pressure"
  required-env: "TAHMO_API_USERNAME TAHMO_API_PASSWORD"
---

# tahmo-fetch

Fetches TAHMO station records in a station Zarr: 5-minute records of the variables you name, or with `--daily` complete-day daily values. It can also list the stations in a box. `--gold-stations` instead reads historical all-Africa daily rainfall per station, and `--gridded` the 0.25° grid built from it.

## Usage

```bash
# List stations in a box (TSV on stdout)
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --list-stations --bbox N/W/S/E
# 5-minute records of chosen variables, for chosen stations or every TA station in a box
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py (--station ID [--station ID ...] | --bbox N/W/S/E) -v VAR [-v VAR ...] --start-time YYYY-MM-DD --end-time YYYY-MM-DD [--workers N] -o OUT.zarr
# Complete-day daily values (all six daily variables unless -v narrows them)
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py (--station ID [--station ID ...] | --bbox N/W/S/E) --daily [-v VAR ...] --start-time YYYY-MM-DD --end-time YYYY-MM-DD [--day-start-hour H] [--workers N] -o OUT.zarr
# Historical station rainfall, no TAHMO login
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --gold-stations [--station ID ... | --bbox N/W/S/E] --start-time YYYY-MM-DD --end-time YYYY-MM-DD -o OUT.zarr
# Historical gridded rainfall, no TAHMO login
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --gridded --start-time YYYY-MM-DD --end-time YYYY-MM-DD [--bbox N/W/S/E] -o OUT.zarr
# Print the latest day with a complete record, and exit
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --probe-latest [--station ID | --bbox N/W/S/E]
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --probe-latest --gridded
```

### Date range
- Station mode: March 2015 to yesterday (`--probe-latest`). Each station starts after March 2015 and has gaps.
- `--gold-stations`, `--gridded`: 2015-03-05 to 2025-09-13, not updated.

### Arguments
- `--list-stations` — print the TA stations in `--bbox` (`station_id`, `name`, `latitude`, `longitude`, ISO `country`) and exit.
- `--station` — station id such as `TA00025`; repeatable. Overrides `--bbox`. An unknown id exits 2.
- `--bbox` — `N/W/S/E`. Without `--station`, selects every `TA` station in the box.
- `--start-time`, `--end-time` — inclusive days, `YYYY-MM-DD`.
- `--variable`, `-v` — variable to fetch, repeatable: `precip`, `temperature`, `humidity`, `pressure`, or any TAHMO code (e.g. `ra` shortwave radiation, `lb` logger battery %, `lv` logger battery voltage; `pr`, `te`, `rh`, `ap` are the first four). `tmax` and `tmin` need `--daily`. An unknown name exits 2 and lists the ones TAHMO knows.
- `--daily` — complete-day values instead of 5-minute records. Only `precip`, `temperature`, `tmax`, `tmin`, `humidity` and `pressure` have them; any other `-v` exits 2. Without `-v`, all six. Station mode without `-v` writes these daily values, with or without `--daily`.
- `--day-start-hour` — with `--daily`: UTC hour each day starts at (default 0). With 6, day D runs 06 UTC D to 06 UTC D+1, as KMSA uses.
- `--workers` — concurrent station downloads (default 8). Lower it if TAHMO throttles.
- `--gold-stations` — read the gold station store (below). Takes `--station`, `--bbox` and the times; with neither, every station.
- `--gridded` — read the gridded store (below). Takes only the times and `--bbox`.
- `--probe-latest` — print the newest complete day in the last 14 days (default stations: the first three TA stations).
- `--output`, `-o` — output Zarr, overwritten.

### Station mode
Both modes start from the same 5-minute records:
- Only records with TAHMO quality flag <= 2 are used; others count as missing. Nothing is filled.
- A station with several sensors of one standard variable gets, per record, the mean of its sensors' readings. First, a rain gauge whose day total is under 0.01 mm while another rain gauge's day total is 0.01 mm or more is taken as blocked and left out for that whole day (days as `--day-start-hour` sets them; UTC days for 5-minute records); then only the remaining readings with the best quality flag at each record count. Several sensors of any other code (such as soil sensors at several depths) exit 1.
- `precip` is a rate in `mm day-1` (each 5-minute amount × 288).
- TAHMO stamps the end of each interval; the output labels each interval or day by its start.

Output: dims `(time, station_id)`, coords `latitude`, `longitude`, `name`, `country`; `featureType="timeSeries"`. Variables are named `precip`, `temperature`, `tmax`, `tmin` (`degree_Celsius`), `humidity` (`1`), `pressure` (`kPa`), or by their TAHMO code with TAHMO's description as `long_name` and its units (`lb` in `percent`, `lv` in `mV`).

5-minute records (`-v`):
- `time` is every 5-minute interval from start-time 00:00 to end-time 23:55 UTC; `data_interval` `5 minute`. Missing records are NaN.
- For hourly windows, or daily ones with an `aggregation_coverage` instead of the complete-day rule, run aggregate-temporal on the output (`--period daily --day-start-hour 6` for 06 UTC days).

Daily values (`--daily`):
- `time` is every requested day; `data_interval` `1 day`. Day D holds the records stamped D H:05 to D+1 H:00.
- A day is NaN unless all 288 records on the 5-minute grid are present, for each variable separately (`tmax`/`tmin` follow `temperature`). Never total over a missing day.

stderr prints each station's complete steps, names each requested station with no data, warns about a `-v` variable no station has, and ends with `VAR: N of M requested stations complete` per variable. Report how many of the requested stations were complete.

Errors: no `TAHMO_API_USERNAME` / `TAHMO_API_PASSWORD` exits 2. A TAHMO timeout, 429 or 5xx is retried after 2, 10 and 30 s. A station that still fails is dropped with a stderr line; no data at all exits 1. If no station returned data and TAHMO did not respond, the error says the TAHMO API is not responding: try again later instead of probing other stations or dates.

### Gold station history (`--gold-stations`)
- Use it first for long historical station rainfall (seconds for all of Africa over 2015–2025); use station mode for recent days or other variables.
- Reads `gs://sheerwater-datalake/hindcasts/tahmo_africa_stations.zarr`: 587 stations, built from the TAHMO release `v0.0.0` gold files with the same complete-day rule as station mode (H = 0).
- Output: as station mode, with `precip` only, an `elevation` coord and a `precip_flag` coord (flags below). Stations with no complete day in the range are left out; missing days are NaN.
- An id with no gold record exits 2; no station in `--bbox` or no day in the range exits 1.

### Gridded history (`--gridded`)
- Use it for rainfall on a grid; it is `--gold-stations` averaged within each 0.25° cell.
- Reads `gs://sheerwater-datalake/hindcasts/tahmo_africa_precip.zarr`: 2015-03-05 to 2025-09-13, not updated. 475 cells from 587 stations, 17.5°W–48.5°E, 29.75°S–15.5°N.
- Output: `precip` (`mm day-1`) on `(time, latitude, longitude)`, a regular 0.25° grid cut to `--bbox`, with coords `precip_count` (stations averaged) and `precip_flag`. Cells with no station are NaN; never fill them.
- Each station goes to its nearest 0.25° cell; a cell-day is the unweighted mean of its stations.
- `precip_flag` (both stores) is a bit mask of suspect station-days, kept in `precip`. Filter with `precip.where(precip_flag == 0)` for extremes or threshold counts.
  - `1` unsupported_extreme: over 150 mm (or a 5-minute record over 25 mm) that neither CHIRPS nor a nearby station supports.
  - `2` stuck_sensor: the same nonzero value repeated for hours.
  - `4` failing_station: a station period far wetter than all its neighbours for months.
- Both need Google Cloud credentials: `GCLOUD_SERVICE_CREDENTIALS` (key JSON), else `GOOGLE_APPLICATION_CREDENTIALS` or ADC. No access, or no data in the box and range, exits 1.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --list-stations --bbox 5.5/33.5/-5/42.5
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --station TA00025 --station TA00026 --daily --start-time 2026-09-01 --end-time 2026-09-30 -o tahmo_kenya.zarr
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --gold-stations --bbox 5.5/33.5/-5/42.5 --start-time 2024-03-01 --end-time 2024-05-31 -o tahmo_gold_kenya.zarr
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --gridded --start-time 2024-03-01 --end-time 2024-05-31 --bbox 5.5/33.5/-5/42.5 -o tahmo_grid_kenya.zarr
```
Lists Kenya's stations, fetches September 2026 daily values for two of them, then March–May 2024 rainfall over Kenya per station and as a grid.
