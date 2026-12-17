---
name: ecmwf-fetch
description: "Fetch an ECMWF S2S (extended-range, 46-day) ensemble forecast for one init date over a lat/lon box from the ECMWF Data Store (ECDS), as a weather-skills Zarr: precipitation, 2 m temperature, SST, winds, radiation, pressure-level fields, ocean variables, 6-hour max/min temperature, potential vorticity and more, for inits back to 2015. Needs a free ECMWF key and can take minutes to an hour. Use dynamical-fetch first: its IFS SUBS datasets carry this forecast for inits from 2023-06-28 without credentials. Use this skill for earlier inits or fields those datasets lack."
license: MIT
compatibility: "Requires Python 3.12 and uv. Needs the eccodes system library (`brew install eccodes` or `apt install libeccodes0`) and ECMWF_DATASTORES_KEY (or a `~/.ecmwfdatastoresrc` file): the personal ECDS token, free with an ECMWF account (https://www.ecmwf.int/user/register), copied from https://ecds.ecmwf.int/how-to-api. The ECDS store URL (`https://ecds.ecmwf.int/api`) is hardcoded, not read from the environment."
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py *)
metadata:
  version: "0.0.15"
  catalog-group: fetchers
  variables: "precip t2m sst d2m mx2t6 mn2t6 u10 v10 msl cape tcw ssrd t gh"
---

# ecmwf-fetch

Fetches one ECMWF S2S ensemble forecast (control plus 100 members, 46 daily leads) as a weather-skills standard dataset Zarr.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --date YYYY-MM-DD --bbox N/W/S/E [-v VAR ...] -o OUT.zarr
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --probe-latest
```

Every request queues on the ECMWF Data Store (ECDS), which needs `ECMWF_DATASTORES_KEY` (your ECDS token) and can take minutes to an hour. For inits from 2023-06-28, `dynamical-fetch --dataset ecmwf-ifs-subs-forecast-46-day-daily-1-5-degree` reads the same forecast in seconds without credentials; use this skill when that dataset lacks the init or field.

### Arguments
- `--date` — init date; the 00 UTC run.

  | Inits | Schedule |
  |---|---|
  | 2015-01-01 to 2023-06-26 | Mondays and Thursdays |
  | 2023-06-28 to today − 2 days | daily |
- `--bbox` — required. `N/W/S/E` decimal degrees; W > E crosses the antimeridian.
- `--variable`, `-v` — short names, several per flag, repeated, or comma-separated (`-v precip t2m`). Default: `precip`. Most used: `precip`, `t2m`, `sst`, `d2m`, `mx2t6`, `mn2t6`, `u10`, `v10`, `msl`, `cape`, `tcw`; radiation `ssrd` (downward solar), `ssr`, `strd`, `str`, `ttr`; pressure levels `gh`, `t`, `u`, `v`, `w`, `q`; `pv` (320 K). ECDS names (`2_m_temperature`) and GRIB names (`2t`, `wtmp`, `tp`) are accepted, as is `precipitation`. An unknown name exits and lists `Available (most used first):`.
- `--probe-latest [IDENT]` — print the newest init ECDS serves (today − 2 days) and exit; no download, no credentials. `IDENT` is ignored.
- `--output`, `-o` — output Zarr, overwritten.

### Output
- Dims `(number, step, latitude, longitude)`, plus `vertical` (hPa, or K for `pv`) for level fields. `number=0` is the control, `1..100` the perturbed members. `step` is daily and labels the start of each 24 h window, so `step=0` is `[init, init+1d)`.
- `precip` (total precipitation) is a rate in `mm day-1`; temperatures are `degree_Celsius`; other units as published. Stamped `weather_skills_source=ecmwf-s2s`.

### Notes
- ECDS refuses inits newer than today − 2 days (real-time embargo); the skill exits 1 before contacting it.
- Set `ECMWF_DATASTORES_KEY` before the first call.
- Pressure-level fields and `pv` are control only: they have data at `number=0` and are NaN for members 1..100.
- Accumulated fields other than `precip` (`cp`, `sf`, `ro`, `sro`, `sshf`, `slhf`, `ssr`, `ssrd`, `str`, `strd`, `ttr`, `ewss`, `nsss`) stay cumulative since init in native units. Requesting them with `precip` exits 2.
- Ocean fields (`t20d`, `zos`, `ocu`, …) are on a 1.0° grid; atmosphere fields are 1.5°. Fetch them in a separate call.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/fetch.py --date 2026-10-12 --bbox 5.5/33.5/-5/42.5 -v precip t2m -o ecmwf_s2s_kenya.zarr
```
Writes 101-member daily precip rates and 2 m temperature for 46 days over Kenya.

## Details

Full variable list and the ECDS request body: [references/REFERENCE.md](references/REFERENCE.md). The output carries a `weather_skills_history` provenance chain.
