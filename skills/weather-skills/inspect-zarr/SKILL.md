---
name: inspect-zarr
description: "Print a short summary of a weather-skills Zarr: dimension sizes, coordinate values, and each data variable's dims, dtype, units and key attributes, without reading the data. On request, min/max/mean with finite and NaN counts (--stats) or the values themselves (--values), for the whole variable or a slice picked by position or coordinate value. Use to see what a Zarr holds, to check value ranges after a fetch or transform, or to read the values of one time step, station, member or short window. Run as `inspect_zarr.py -i IN.zarr`."
license: MIT
compatibility: Requires Python 3.12 and uv.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py *)
metadata:
  version: "0.0.11"
  catalog-group: agent-tooling
---

# inspect-zarr

Prints the structure of a Zarr, like printing an xarray Dataset; it writes nothing. By default it reads no data values, so it is fast on any store. Add `--stats` for value statistics or `--values` for the values themselves, and narrow them to the variables and slice you need with `--var`, `--isel` and `--sel`. Output has hard limits, so ask for what you need instead of a bigger dump.

`--stats` and `--values` read at most 10,000,000 cells per variable. Over that, inspect-zarr prints a warning and no values: narrow the selection, or reduce the data first with `aggregate-temporal` or `summarize-dim` (e.g. a regional or monthly mean) and inspect the result.

Every skill that writes a Zarr already prints `Wrote: PATH (VAR UNITS, …)`, so there's no need to inspect an output just to confirm it was written or to read its variable names and units. Inspect once when you need dims, coordinate values, or value ranges, not after every step.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py -i IN.zarr [--format human|json] [--var NAME ...] [--isel DIM=N|DIM=START:STOP ...] [--sel DIM=VALUE|DIM=START/STOP ...] [--stats] [--values] [--max-values N] [--skip-nan]
```

### Arguments
- `--input`, `-i` — any Zarr store, a folder or a zipped Zarr (gridded, forecast, or station).
- `--format` — `human` or `json`. Default: `human`.
- `--var` — summarize only this data variable; repeat for more. Without it, the first 20 data variables are listed and the rest are named in one line.
- `--isel` — keep part of one dimension by position: `DIM=N` (one entry; the dimension is dropped and its value shows as a scalar coordinate) or `DIM=START:STOP` (STOP excluded; either end may be empty; negatives count from the end). Repeat for more dimensions. E.g. `--isel time=-1`, `--isel number=0 --isel step=0:4`.
- `--sel` — the same by coordinate value: `DIM=VALUE` or `DIM=START/STOP` (both ends included; either may be empty). Numeric coordinates pick the nearest value for a single `VALUE`; dates, durations and strings must match. On a coordinate that runs downward (e.g. latitude north to south), give `START/STOP` in that same order. E.g. `--sel station_id=TA00073 --sel time=2026-03-01/2026-03-31`, `--sel latitude=-1.3 --sel longitude=36.8`.
- `--stats` — print `finite N/M`, `min`, `max` and `mean` of each summarized variable, over the selection.
- `--values` — print the first `--max-values` cells of each summarized variable, over the selection.
- `--max-values` — values shown per coordinate and with `--values`, 1 to 100. Default: `24`. Longer coordinates show the first and last values plus the total count. To read particular values, narrow with `--isel` / `--sel` until the slice fits, e.g. one station's series or one map row.
- `--skip-nan` — with `--values`, print the first finite values instead of the first cells. Off by default.

### Output
- `Dimensions`: each dim and its size, after `--isel` / `--sel`.
- `Coordinates`: name, dims, dtype, units (the `units` attribute as stored), and values. Times print as dates; forecast `step` prints as durations (`7 days`, `0 days 03:00:00`).
- `Data variables`: name, dims, dtype, shape, units (as stored); the attrs `long_name`, `standard_name`, `cell_methods`, `aggregation_period`, `data_interval` when set.
  - With `--stats`: `finite N/M  min …  max …  mean …`. Datetime variables get NaT counts and the date range, with no mean.
  - With `--values`: `sample:` the first cells in order, NaN included, so they line up with the coordinate values; with `--skip-nan`, the first finite values. A cut-off sample ends `(K of N cells)` (`(K of N finite cells)` with `--skip-nan`).
- `Attributes`: every dataset-level attribute (e.g. `climatology_start_time`, `weather_skills_source`) except `weather_skills_history`, which the `provenance` skill reads. Values past 200 characters are cut and end `… (N chars)`. Omitted when there are none.
- Data variables left out (past the first 20, or not named by `--var`) are listed in one line, up to 50 names.
- `json`: the same as `{"dims", "coords", "data_vars", "attrs", "omitted_data_vars"}`. Coord entries have `values`, `truncated`, `size`; variable entries have `dims`, `shape`, `dtype`, `units`, `attrs`, with `--stats` also `n`, `n_finite`, `n_nan`, `min`, `max`, `mean` (NaN as `null`), and with `--values` also `sample`, `sample_of`, `sample_truncated`. `omitted_data_vars` is `{"count", "names"}`.
- A warning on stderr names each variable too large for `--stats` / `--values`.

### Notes
- The store is opened lazily: a plain call reads only coordinates and metadata, and `--stats` / `--values` read only the Zarr chunks holding the selection.
- The processing history (`weather_skills_history`) is not printed.

### Examples
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py -i chirps_kenya.zarr
```
Prints the time, latitude and longitude axes of the Kenya CHIRPS grid and the dims, dtype and units of `precip`.

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py -i chirps_kenya.zarr --var precip --stats
```
Adds the range, mean and NaN count of `precip`, e.g. to check units or set a plot colour range.

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/inspect_zarr.py -i tahmo_daily.zarr --sel station_id=TA00073 --sel time=2026-03-01/2026-03-31 --values --max-values 31
```
Prints the 31 March daily values at station TA00073, in date order.
