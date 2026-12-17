---
name: clim-fetch
description: "Fetch a precomputed daily climatology (mean and standard deviation for each day of the year) of precipitation, sea-surface temperature, 2 m temperature or 10 m wind from a public Sheerwater mirror of IMERG, ERA5, CHIRPS, ECMWF IFS, GEFS, OISST or NOAA CPC RFE2 (Africa) (each averaged over a fixed base period between 1990 and 2025), laid onto a real calendar date range, as a weather-skills Zarr. Use when a task needs a climatological baseline for anomalies, verification or comparison."
license: MIT
compatibility: Requires Python 3.12 and uv. Reads a static climatology Zarr from the public GCS bucket sheerwater-public-datalake over anonymous HTTPS; no credentials required.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py *)
metadata:
  version: "0.0.19"
  catalog-group: fetchers
  variables: "precip sst"
---

# clim-fetch

Reads a day-of-year climatology and gives each date in the requested window the values for its month and day. With `--max-lead` or `--like-forecast` it gives each init date its forecast-lead climatology, laid out like a forecast.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --dataset ID --start-time YYYY-MM-DD --end-time YYYY-MM-DD -o OUT.zarr \
  [-v VAR] [--prediction-timedelta DAYS | --max-lead DURATION] [--bbox N/W/S/E]
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --dataset ID --like-forecast FORECAST.zarr -o OUT.zarr [-v VAR] [--bbox N/W/S/E]
```

| `--dataset` | `--variable` | Grid | Leads (days) | Base period |
| --- | --- | --- | --- | --- |
| `imerg_final` | `precip` | 0.1° | 0 | 1998–2024 |
| `era5` | `precip` | 0.25° | 0 | 1990–2019 |
| `chirps` | `precip` | 0.05° | 0 | 1998–2024 |
| `ecmwf_ifs` | `precip`, `sst`, `uwind10m`, `vwind10m` | 1.5° | 0–45 | 2006–2024 |
| `gefs` | `precip`, `tmp2m` (2 m temperature) | 1° | 0–34 | 1999–2018 |
| `oisst` | `sst` | 0.25° | 0 | 1990–2025 |
| `rfe` | `precip` (NOAA CPC RFE2, Africa 40S–40N, 20W–55E) | 0.1° | 0 | 2001–2024 |

Base period: the whole years each mirror averaged over. `--start-time` / `--end-time` can be any calendar dates, past or future.

An unmirrored pair (e.g. `era5` `tmp2m`) exits 1 and lists the available pairs.

### Arguments
- `--dataset` — source id from the table.
- `--start-time`, `--end-time` — inclusive calendar window; one output row per day. Required unless `--like-forecast` is given.
- `--variable`, `-v` — variable from the table. Default: `precip`.
- `--prediction-timedelta` — forecast lead in whole days; the climatology of the value valid that many days after each init date. Default: 0. An unavailable lead exits 2 and lists the available ones.
- `--max-lead` — every daily lead that ends by this one, as in the forecast fetchers: `28D` gives `step` 0 to 27 days. Each row is then an init date, with the leads on a `step` axis (see Forecast weeks). Not with `--prediction-timedelta`.
- `--like-forecast` — a forecast Zarr to match: the output takes its init time(s) and its `step` values (whole days), on the same layout. Replaces `--start-time`, `--end-time`, `--prediction-timedelta` and `--max-lead`; pass `--bbox` as usual.
- `--bbox` — `N/W/S/E` decimal degrees. Omit for the full grid.
- `--output`, `-o` — output Zarr, overwritten.

### Output
- Dims `(latitude, longitude, time)`, one row per calendar day in the window. With `--max-lead` or `--like-forecast`: `(time, step, latitude, longitude)`, one `time` per init date, or `(step, latitude, longitude)` with scalar `time` for a single `--max-lead` init, as a forecast fetch writes (`--like-forecast` keeps the forecast's own `time` layout); `step = s` is the daily mean over `[init + s, init + s + 1 day)`, so `step = 0` is the first forecast day (lead day 1).
- Variables `<var>_avg` (mean) and `<var>_std` (standard deviation), e.g. `precip_avg`, `precip_std`. Precip is `mm day-1`; `sst` and `tmp2m` are `degree_Celsius`; winds are `m/s`.
- Each variable has `aggregation_period` and `data_interval` `1 day`. Global attrs `climatology_dataset`, `climatology_variable`, `climatology_prediction_timedelta_days` (the lead, or the list of `step` leads).
- `climatology_start_time` and `climatology_end_time` give the first and last dates the mirror averaged over (e.g. `1998-01-01` and `2024-12-31`), when the mirror records them; stderr prints them or says they are not recorded. For a known base period, or a dataset or variable not mirrored here, compute one with `climatology` from a multi-year daily fetch.

### Notes
- Always pass `--bbox` for `chirps` and `imerg_final`; without it the whole global year is read (tens of GB).
- Feb 29 is used only in leap years. Every year in the window gets the same values for the same month and day.
- For `ecmwf_ifs` and `gefs` at lead N, Jan 1 to Jan N are NaN (with `--max-lead` or `--like-forecast`: inits whose lead N runs past Dec 31); stderr lists every date or init with no value.
- Observation fetchers name the variable `precip` or `sst`, not `precip_avg`; rename the mean first (edit-coords `--rename precip_avg=precip`) before subtracting by name.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --dataset chirps --start-time 2026-10-01 --end-time 2026-12-31 \
  --bbox 5.5/33.5/-5/42.5 -o chirps_clim_kenya.zarr
```
Writes daily CHIRPS `precip_avg` / `precip_std` over Kenya for October–December 2026.

## Details

**Source.** Each climatology is `gs://sheerwater-public-datalake/climatologies/<dataset>_<variable>_1d.zarr`.

**Weekly means.** For weekly or rolling means of the daily climatology, run aggregate-temporal on its output (`--period weekly`, or `--window '7 day'` for one 7-day mean per date). Pass `-v precip_avg` (or the variable's own `_avg`): averaging daily `_std` values does not give a weekly standard deviation.

**Forecast weeks.** For a climatology matched to a forecast's leads, fetch the forecast only as far as you need it (dynamical-fetch `--max-lead 28D` for weeks 1–4), pass it with `--like-forecast`, then aggregate `step` the same way as the forecast:
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --dataset ecmwf_ifs --like-forecast ecmwf_fc.zarr --bbox 20/20/-20/80 -o ecmwf_clim_leads.zarr
```
Without the forecast file, `--start-time 2026-11-28 --end-time 2026-11-28 --max-lead 28D` gives the same init and steps 0–27 days. Then aggregate-temporal `--period weekly --time-dim step` gives weeks 1–4 at `step` 0, 7, 14 and 21 days, matching the forecast's weekly steps; after renaming `precip_avg` to `precip` (see Notes), difference subtracts week by week. The steps line up with dynamical-fetch daily forecasts, whose `step` also marks the start of each day.

Each `ecmwf_ifs` lead is stored as one whole-globe chunk (about 35 MB per variable), so `--bbox` does not shrink the download: 28 leads read about 2 GB.
