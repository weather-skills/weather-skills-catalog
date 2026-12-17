---
name: ensemble-blend
description: "Pool the members of two or more ensemble forecasts (e.g. ECMWF, GEFS, ICON) into one grand ensemble with a weight per model, optionally per lead (week1, week2, ...). Each member of model k counts w_k / N_k, so models with different member counts combine correctly. Writes either an ordinary equal-weight ensemble in which members repeat in proportion to their weight, or every member once with a member_weight coordinate. Use for a multi-model probabilistic blend: exceedance probabilities, quantiles or spread from several models with blend weights."
license: MIT
compatibility: Requires Python 3.12 and uv.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/ensemble_blend.py *)
metadata:
  catalog-group: transforms
---

# ensemble-blend

Combines several ensemble forecasts into one grand ensemble (a weighted linear pool). Members are never averaged or matched across models; each model's members are pooled with that model's share of the weight.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/ensemble_blend.py -i A.zarr -i B.zarr [-i ...] -o OUT.zarr \
  [--label NAME ...] [--weights W.json | --weight NAME=W ...] [-v VAR] \
  [--method copies|weighted] [--members M] [--seed 0]
```

### Arguments
- `--input`, `-i` — one ensemble forecast per model (repeat, at least twice). Each has a member dim (`number`, `member` or `realization`; none = one member) and a lead axis: `step` with a scalar or single init `time`, or `time` of valid dates. All inputs use the same lead axis kind and the same grid (or stations).
- `--label` — a name per `-i`, in order; these are the names in `--weights`. Default: the file name up to `_weekly`, `_daily`, `_monthly` or `_init` (`gefs_weekly_init2026-11-30.zarr` → `gefs`).
- `--weights` — a JSON file or JSON text. Either one weight per model for every lead, `{"ecmwf": 0.5, "gefs": 0.3, "icon": 0.2}`, or one entry per lead, `{"week1": {"ecmwf": 0.6, "gefs": 0.4}, "week2": {...}}` (keys `weekN`, `leadN` or `N`: 1-based positions along the blended lead axis). Weights are scaled to add to 1 per lead. A model missing from an entry gets 0. Default: equal weights.
- `--weight` — `NAME=W` (repeat): one weight per model for every lead, instead of `--weights`.
- `--variable`, `-v` — the variable to blend. Default: each input's first data variable.
- `--method` — `copies` (default): an ordinary ensemble where every member counts the same and members repeat in proportion to their weight, for any skill that treats members as equal. `weighted`: every member once, with its weight as the `member_weight` coord; exact, but only weight-aware calculations use it.
- `--members` — `copies` only: the size of the blended ensemble. Default: the smallest size that keeps every probability within 0.01 of the exact weighted pool, at most 1000 (usually 800–1000 for ECMWF/GEFS/ICON; rule under Details). A smaller number gives a smaller file at a larger error, which stderr reports.
- `--seed` — `copies` only: seed for which members get an extra copy when a model's slots do not divide evenly. Default: `0`.
- `--output`, `-o` — output Zarr.

### Output
- The variable on `(number, step or time, space...)`, in the first input's units (others converted; incompatible units exit 2), `long_name` ending in `(grand ensemble)`. With `step`, the scalar `time` is the first input's init.
- `--method copies`: `number` 0..M-1 with coords `source_model` and `source_member` on `(lead, number)`.
- `--method weighted`: every member once, with `member_weight` on `(lead, number)` (sums to 1 per lead; 0 where a model has no data), and `source_model`, `source_member` on `number`.
- stderr: the weights and member counts per lead, and for `copies` the error bound against the exact weighted pool.

### Notes
- With weights that change by lead, a member's sequence over leads can switch models: fine for per-lead statistics, not for spells or multi-week totals (see Details).
- Inputs must be on one grid or station set: regrid first (e.g. coarsen `--reference-grid`). Leads are matched by label: same `step` values, or the same valid dates on `time`.

### Example
```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/ensemble_blend.py -i ecmwf_weekly.zarr -i gefs_weekly.zarr -i icon_weekly.zarr \
  --weights blend_weights_2026-11-30.json -o grand_ensemble_weekly.zarr
```
Pools the 101 ECMWF, 31 GEFS and 40 ICON members of each week with that week's weights into one equal-weight ensemble, ICON sitting out the weeks it does not reach.

## Details

### Background
- Ensemble size for `--method copies`: by default, the smallest size that gives every member at least one slot (`max N_k / w_k`, rounded up) and keeps every probability within 0.01 of the exact weighted pool, at most 1000. If none reaches 0.01, the size closest to it; if keeping every member needs more than 1000, 1000. For ECMWF/GEFS/ICON (101/31/40 members) that is usually 800–1000. Pass a smaller number for a smaller file at a larger error, which stderr reports.
- With the same weights at every lead, each slot is the same source member at every lead, so a member's sequence over leads stays one model run. With weights that change by lead, a slot can switch between models from one lead to the next. That is fine for per-lead statistics (weekly totals, weekly exceedance), not for statistics across leads such as spells or multi-week totals. For those, blend with one weight set across leads, or aggregate before blending.
- A model with no data at a lead (shorter forecast, all NaN) gets weight 0 there, and the other weights at that lead are scaled up to add to 1 (noted on stderr). A lead where no weighted model has data exits 2.
- Members that are NaN everywhere (padding from stacking ensembles of different size) are dropped.
- Bias differences between models show up as extra spread in the pool. Bias-correct the models first if their climates differ.
- With `--method weighted`, statistics need the weights: in xarray, `da.weighted(ds.member_weight).mean("number")`. Plain averaging over `number` ignores them.
- Attrs: `ensemble_blend_weights` (JSON, the weights used per lead after rescaling), `ensemble_blend_members` (members per model), `ensemble_blend_method`, `ensemble_blend_weight_source` (`given` or `equal`), `ensemble_blend_inits` (each model's init) for `step` inputs, and for `copies` that keep every member `ensemble_blend_max_probability_error`.
- How copies work: model k gets `M × w_k` slots (rounded so they add to M). Each of its `N_k` members fills `floor(slots / N_k)` of them, and the remaining slots go to randomly chosen members (one extra copy each). With weights 0.6 / 0.4, 4 and 2 members, and 20 slots, every A member appears 3 times and every B member 4 times: exactly the weighted pool. Otherwise the model shares are off the weights by at most `1/M`, and some members of a model have one copy more than the others. Both errors are counted in the bound on stderr and in `ensemble_blend_max_probability_error`: no probability from the copies differs from the exact weighted pool by more than that.
- A probability from the blend equals the weighted sum of each model's own probability: `P = Σ w_k P_k`. For one threshold, that is a shortcut that needs no pooled ensemble.
