---
name: label-group
description: "Add label coords to a gridded or station Zarr: the country, admin-1 / admin-2 unit (province, state, county), subregion, continent, or GeoJSON polygon each cell or station lies in, or a time label (month, year, day of year, hour of day, month groups such as MAM,OND, or hour ranges such as 00-03,03-06, optionally in local time). Data is unchanged. Use to group, select, or plot data by region, season, or time of day."
license: MIT
compatibility: Requires Python 3.12 and uv.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/label_group.py *)
metadata:
  version: "0.0.9"
  catalog-group: transforms
---

# label-group

Adds label coords along space or time so a later step can group, select, or plot by them. Data variables are unchanged.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/label_group.py -i IN.zarr -o OUT.zarr \
  [--level country|admin_1|admin_2|subregion|continent | --geojson FILE --property NAME] \
  [--time month|year|dayofyear|hour|GROUPS ...] [--utc-offset HOURS]
```

### Arguments
- `--input`, `-i` — input Zarr, gridded or station.
- `--output`, `-o` — output Zarr, replaced if it exists.
- `--level` — label each cell or station with the country, admin_1, admin_2, UN subregion, or continent containing it. Country, subregion and continent outlines are bundled; admin_1 / admin_2 outlines are downloaded, as in `clip-region`.
- `--geojson` — label by the polygons of this GeoJSON FeatureCollection instead.
- `--property` — with `--geojson`: the feature property holding each polygon's label; every feature must have it.
- `--time` — repeatable. `month`, `year`, `dayofyear`, `hour`, month groups as comma-separated runs of month initials (`MAM,OND`), or hour ranges as comma-separated `START-END` (`00-03,03-06`; END is exclusive and may wrap past midnight, `21-00`, `22-02`).
- `--utc-offset` — with `--time`: hours added to UTC before labelling, so labels are in local time (`3` for East Africa Time, `5.5` for India), from -12 to 14. Needs steps shorter than a day; daily and longer steps keep the day they are stamped on. Default 0.

Pass at least one of `--level`, `--geojson`, `--time`; `--level` and `--geojson` are mutually exclusive.

### Output
- `--level L`: coord `L` holding resolve-region keys (`kenya`, `kenya-nairobi`), plus `L_name` with display names (`Nairobi`).
- `--geojson`: coord named after `--property`.
- `--time month|year|dayofyear|hour`: integer coord of that name along `time`.
- `--time GROUPS`: coord `month_group` (month groups) or `hour_group` (hour ranges) along `time`, holding the group as passed (`MAM`, `00-03`).
- Time labels come from the start of each step's CF `time_bounds` cell when it has one (a week labelled by its last day goes by its first), else from `time`. Overlapping cells (rolling windows) go by `time`.
- Time label coords carry the `--utc-offset` in attr `utc_offset_hours`, which `summarize-dim --by` reads.
- Anything outside every unit or group gets `""`.
- An hour range takes every step whose start hour falls in it: with 5-minute data, 02:55 is in `00-03`.
- A month group crossing December takes the year it begins: Dec 2023 to Feb 2024 is `DJF`, `year` 2023.

### Notes
- A grid cell belongs to the unit containing its centre; where units overlap, it keeps the first. A station just outside every outline joins the nearest unit within 0.1°. stderr reports both.
- Labels are accepted by `clip-region --region`, except names repeated within a country, which get `_2`, `_3`, ... suffixes.
- `--time` needs a `time` dimension; run `step-to-time` first on a forecast.
- Pass the coords to `summarize-dim --by` for per-label statistics.
- Longitudes must be in -180..180.
- An existing coord of the same name is an error.

### Examples
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/label_group.py -i chirps_kenya_daily.zarr -o chirps_kenya_labelled.zarr --level admin_1 --time year --time MAM,OND
```
Labels each CHIRPS cell with its Kenyan county and each day with its year and `MAM` or `OND` season.

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/label_group.py -i tahmo_winds.zarr -o tahmo_winds_labelled.zarr \
  --time 00-03,03-06,06-09,09-12,12-15,15-18,18-21,21-00 --utc-offset 3
```
Labels each station reading with its 3-hour block of the day in East Africa Time, as coord `hour_group`.
