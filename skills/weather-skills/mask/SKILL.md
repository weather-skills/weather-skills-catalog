---
name: mask
description: "Set a weather-skills Zarr's values to NaN wherever other Zarrs have no value (--valid-in) or a 0/1 mask is 0 (--true-in); every other value is unchanged. Works on gridded and station datasets. Use to keep only the days and points where every source has data before comparing products, to keep only land cells, or to hide the cells or dates a 0/1 indicator rules out before plotting, taking quantiles or building a climatology. To cut to a region's boundary, use clip-region."
license: MIT
compatibility: Requires Python 3.12 and uv.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/mask.py *)
metadata:
  version: "0.0.2"
  catalog-group: transforms
---

# mask

Keeps a value only where every reference allows it, and sets the rest to NaN.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/mask.py -i IN.zarr -o OUT.zarr \
  [--valid-in REF.zarr ...] [--true-in MASK.zarr ...] [--variable VAR]
```

### Arguments
- `--input`, `-i` — input Zarr.
- `--valid-in` — repeatable: keep a point only where this Zarr has a value. A value of 0 counts as a value.
- `--true-in` — repeatable 0/1 mask, such as an `indicator` output: keep a point only where it is 1. A missing value counts as 0. A mask with other values, such as a land-sea fraction, is refused; make it 0/1 with `indicator` first.
- `--variable`, `-v` — data variable to mask. Default: every data variable. In a reference holding several variables, the one with this name is read.
- `--output`, `-o` — output Zarr.

Every `--valid-in` and `--true-in` must hold for a point to be kept. To keep points where any of several 0/1 masks is 1, add them into one mask first.

### Output
The input with the removed values set to NaN; dims, coords, and attributes unchanged. Integer variables become float. Prints, for each variable, how many values it set to NaN.

### Notes
- Each reference must hold one data variable, or one named `--variable`; `drop` the others first.
- Dims match by name, and labels must match exactly. A label the reference lacks counts as invalid, so a reference with fewer dates or stations cuts the output to its own.
- A reference without some of the input's dims holds along them: a land mask with no `time` applies to every date. A mask with a one-entry `time` applies to that date only; `select` it out first.
- A reference with dims the input lacks is refused. Relabel a forecast's leads with `step-to-time`, or sample a grid at stations with `point-value`, first.
- Exits 2 when no reference is given, `--variable` does not exist, a `--true-in` mask holds values other than 0 and 1, a reference has several variables or extra dims, or a variable to mask lacks a reference's dims. Exits 1 when a reference, or all of them together, keep no point of the input.

### Example
Keep only the station-days where TAHMO and all four products have rain values, for each product in turn:
```bash
for p in tahmo lr nrt chirps imerg; do
  uv run ${CLAUDE_SKILL_DIR}/scripts/mask.py -i $p.zarr -o masked_$p.zarr \
    --valid-in tahmo.zarr --valid-in lr.zarr --valid-in nrt.zarr \
    --valid-in chirps.zarr --valid-in imerg.zarr
done
```
Every masked file then has the same days and stations, so scores, quantiles and extremes compare like with like.

Show rainfall anomalies only where they agree with the MJO, for a map where the other cells are blank. `indicator` takes all `and` or all `or`, so build each case and add them (they never overlap):
```bash
indicator -i anom.zarr -o wet.zarr --rule 'precip > 0mm/d and olr_mjo <= -5W/m2'
indicator -i anom.zarr -o dry.zarr --rule 'precip < 0mm/d and olr_mjo >= 5W/m2'
concat -i wet.zarr -i dry.zarr --dim kind --coords wet,dry -o kinds.zarr
summarize-dim -i kinds.zarr --dim kind --method sum -o consistent.zarr
uv run ${CLAUDE_SKILL_DIR}/scripts/mask.py -i anom.zarr -v precip --true-in consistent.zarr -o anom_mjo.zarr
```

Land cells only, from an `indicator` land mask with no `time` (see `indicator`):
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/mask.py -i chirps.zarr --true-in land.zarr -o chirps_land.zarr
```
