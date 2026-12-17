# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "numpy",
#   "pandas",
#   "xarray",
# ]
# ///
"""Print a short summary of a Zarr: dimensions, coordinates, and each variable's dims, dtype and units; value statistics on request."""

import json
import math
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr
from weather_skills_core import UsageError, weather_skill
from weather_skills_core.provenance import zipped_zarr

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.11"

# Hard output limits, so one call can't flood the caller's context.
_MAX_VALUES_CAP = 100  # values per coordinate and per data sample
_MAX_VARS = 20  # data variables summarized without --var
_MAX_NAMES = 50  # names listed for the data variables left out
_MAX_ATTR_CHARS = 200  # characters per attribute value
_MAX_STAT_CELLS = 10_000_000  # cells per variable read for --stats / --values (about 80 MB)
# Variable attrs worth showing: what the values are and how they were made.
_KEY_ATTRS = (
    "long_name",
    "standard_name",
    "cell_methods",
    "aggregation_period",
    "data_interval",
)


def _fmt(v):
    """A NumPy value as a JSON-ready one: dates as text, NaN as None."""
    if isinstance(v, np.datetime64):
        s = str(np.datetime_as_string(v, timezone="naive"))
        return s.split("T", 1)[0] if "T00:00:00" in s else s
    if isinstance(v, np.timedelta64):
        # Lead times as "7 days" / "0 days 03:00:00", not raw nanoseconds.
        td = pd.Timedelta(v)
        if pd.isna(td):
            return "NaT"
        if td % pd.Timedelta(days=1) == pd.Timedelta(0):
            return f"{td.days} day" if td.days == 1 else f"{td.days} days"
        return str(td)
    v = v.item() if isinstance(v, np.generic) else v
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v if type(v) in (int, float, str, bool) else str(v)


def _clip(v):
    s = str(v)
    return s if len(s) <= _MAX_ATTR_CHARS else f"{s[:_MAX_ATTR_CHARS]}… ({len(s)} chars)"


def _show(v):
    if v is None:
        return "nan"
    return f"{v:g}" if isinstance(v, float) else str(v)


@weather_skill(
    name="inspect-zarr",
    version=_SKILL_VERSION,
    output=False,
)
@weather_skill.argument(
    "-i", "--input", type=Path, required=True, help="Zarr store: a folder or a zipped Zarr."
)
@weather_skill.argument("--format", choices=["human", "json"], default="human")
@weather_skill.argument(
    "--max-values",
    type=int,
    default=24,
    help=f"Values printed per coordinate and per data-variable sample, 1 to {_MAX_VALUES_CAP} (default 24).",
)
@weather_skill.argument(
    "--var",
    action="append",
    help="Summarize only this data variable (repeatable). "
    f"Without it, the first {_MAX_VARS} data variables are summarized.",
)
@weather_skill.argument(
    "--isel",
    action="append",
    help="Keep part of a dimension by position before summarizing: DIM=N or DIM=START:STOP "
    "(STOP excluded, negatives count from the end). Repeatable.",
)
@weather_skill.argument(
    "--sel",
    action="append",
    help="Keep part of a dimension by coordinate value before summarizing: DIM=VALUE or "
    "DIM=START/STOP (both included). Numeric values pick the nearest. Repeatable.",
)
@weather_skill.argument(
    "--stats",
    action="store_true",
    help="Print finite/NaN counts, min, max and mean of each summarized variable "
    f"(of the --isel / --sel selection). Up to {_MAX_STAT_CELLS} cells per variable.",
)
@weather_skill.argument(
    "--values",
    action="store_true",
    help="Print the first --max-values cells of each summarized variable "
    f"(of the --isel / --sel selection). Up to {_MAX_STAT_CELLS} cells per variable.",
)
@weather_skill.argument(
    "--skip-nan",
    action="store_true",
    help="With --values, print the first finite values instead of the first cells.",
)
def inspect_zarr(input, format, max_values, skip_nan, var, isel, sel, stats, values, **kwargs):
    """Print a short summary of a Zarr: dimensions, coordinates, and each variable's dims, dtype and units; value statistics on request."""
    if not 1 <= max_values <= _MAX_VALUES_CAP:
        raise UsageError(f"--max-values must be 1 to {_MAX_VALUES_CAP}.")
    # Opened lazily and without pint units, so only the values asked for are read.
    if not input.exists():
        raise UsageError(f"input not found: {input}")
    if input.is_file():
        if not zipfile.is_zipfile(input):
            raise UsageError(f"{input} is a file, not a Zarr store (a folder or a zipped Zarr)")
        store, group = zipped_zarr(input)
        ds = xr.open_zarr(store, group=group, consolidated=False)
    else:
        ds = xr.open_zarr(input)

    for flag, spec in [("--isel", s) for s in isel or []] + [("--sel", s) for s in sel or []]:
        dim, _, value = spec.partition("=")
        if dim not in ds.dims or not value:
            raise UsageError(
                f"{flag} {spec!r}: expected DIM=VALUE with DIM one of {', '.join(map(str, ds.dims))}."
            )
        if flag == "--isel":
            where = f"{dim} has {ds.sizes[dim]} entries"
            try:
                if ":" in value:
                    start, stop = (int(x) if x else None for x in value.split(":", 1))
                    picked = ds.isel({dim: slice(start, stop)})
                else:
                    picked = ds.isel({dim: int(value)})
            except ValueError:
                raise UsageError(f"--isel {spec!r}: positions must be integers.") from None
            except IndexError:
                raise UsageError(f"--isel {spec!r}: {where}.") from None
        else:
            if dim not in ds.coords:
                raise UsageError(f"--sel {spec!r}: {dim} has no coordinate values; use --isel.")
            labels = ds[dim].values
            where = f"{dim} runs {_show(_fmt(labels[0]))} to {_show(_fmt(labels[-1]))}"
            numeric = labels.dtype.kind in "iuf"
            try:
                if "/" in value:
                    start, stop = (x or None for x in value.split("/", 1))
                    if numeric:
                        start, stop = (x and float(x) for x in (start, stop))
                    picked = ds.sel({dim: slice(start, stop)})
                elif numeric:
                    picked = ds.sel({dim: float(value)}, method="nearest")
                else:
                    picked = ds.sel({dim: value})
            except (KeyError, ValueError, TypeError):
                raise UsageError(f"--sel {spec!r}: no match; {where}.") from None
        if dim in picked.dims and not picked.sizes[dim]:
            raise UsageError(f"{flag} {spec!r}: selects nothing; {where}.")
        ds = picked

    names = [str(n) for n in ds.data_vars]
    if var:
        unknown = [v for v in var if v not in names]
        if unknown:
            raise UsageError(
                f"--var {', '.join(unknown)} not in the Zarr; its data variables: "
                f"{', '.join(names[:_MAX_NAMES])}{' …' if len(names) > _MAX_NAMES else ''}"
            )
        shown_names = list(dict.fromkeys(var))
    else:
        shown_names = names[:_MAX_VARS]
    omitted = [n for n in names if n not in shown_names]

    coords = []
    for name, da in ds.coords.items():
        arr = da.values.reshape(-1)
        preview = [_fmt(x) for x in arr[:max_values]]
        if arr.size > max_values:
            # Long coordinates: the first and last values around "…".
            tail = max_values // 2
            preview = [*preview[: max_values - tail], "…"]
            preview += [_fmt(x) for x in arr[arr.size - tail :]] if tail else []
        coords.append(
            {
                "name": name,
                "dims": list(da.dims),
                "dtype": str(arr.dtype),
                "units": da.attrs.get("units"),
                "size": int(arr.size),
                "values": preview,
                "truncated": arr.size > max_values,
            }
        )

    data_vars = []
    for name in shown_names:
        da = ds[name]
        v = {
            "name": name,
            "dims": list(da.dims),
            "shape": [int(s) for s in da.shape],
            "dtype": str(da.dtype),
            "units": da.attrs.get("units"),
            "attrs": {k: _clip(da.attrs[k]) for k in _KEY_ATTRS if da.attrs.get(k) is not None},
        }
        data_vars.append(v)
        # Data values are read only on request, and only for a small enough selection.
        if not (stats or values):
            continue
        if da.size > _MAX_STAT_CELLS:
            print(
                f"warning: {name} has {da.size} cells, over the {_MAX_STAT_CELLS} limit for "
                "--stats / --values; narrow it with --isel / --sel, or reduce it with "
                "aggregate-temporal or summarize-dim and inspect the result.",
                file=sys.stderr,
            )
            continue
        flat = da.values.reshape(-1)
        kind = flat.dtype.kind
        valid = flat
        if kind in "fmM":
            valid = flat[~np.isnat(flat)] if kind in "mM" else flat[np.isfinite(flat)]
        if stats:
            v.update(n=int(flat.size), n_finite=None, n_nan=None, min=None, max=None, mean=None)
            if kind in "biufmM":
                v["n_finite"], v["n_nan"] = int(valid.size), int(flat.size - valid.size)
                if valid.size:
                    v["min"], v["max"] = _fmt(valid.min()), _fmt(valid.max())
                    if kind not in "mM":
                        v["mean"] = _fmt(float(valid.sum(dtype="float64")) / valid.size)
        if values:
            # The first cells in order, NaN included, so they line up with the
            # coordinates; with --skip-nan the first finite values.
            pool = valid if skip_nan else flat
            v["sample"] = [_fmt(x) for x in pool[:max_values]]
            v["sample_of"] = (
                f"{pool.size} finite cells"
                if pool is valid and kind in "fmM"
                else f"{pool.size} cells"
            )
            v["sample_truncated"] = pool.size > max_values
            if v["sample_truncated"]:
                v["sample"].append("…")
    # Dataset-level attrs, minus the processing history (the provenance skill reads that).
    attrs = {str(k): _clip(v) for k, v in ds.attrs.items() if k != "weather_skills_history"}

    if format == "json":
        omitted_json = {"count": len(omitted), "names": omitted[:_MAX_NAMES]}
        dims = {str(k): int(n) for k, n in ds.sizes.items()}
        payload = {"dims": dims, "coords": coords, "data_vars": data_vars, "attrs": attrs}
        print(json.dumps({**payload, "omitted_data_vars": omitted_json}, indent=2))
        return

    print("Dimensions:")
    for name, size in ds.sizes.items():
        print(f"  {name}: {size}")
    print("\nCoordinates:")
    for c in coords:
        units = f" [{c['units']}]" if c["units"] else ""
        extra = f"  ({c['size']} values)" if c["truncated"] else ""
        print(f"  {c['name']} ({', '.join(c['dims']) or 'scalar'}) {c['dtype']}{units}")
        print(f"    {', '.join(_show(x) for x in c['values'])}{extra}")
    print("\nData variables:")
    for v in data_vars:
        units = f" [{v['units']}]" if v["units"] else ""
        shape = " × ".join(map(str, v["shape"])) or "scalar"
        print(f"  {v['name']} ({', '.join(v['dims'])}) {v['dtype']} {shape}{units}")
        for key, val in v["attrs"].items():
            print(f"    {key}: {val}")
        if "n" in v:
            counts = (
                f"finite {v['n_finite']}/{v['n']}" if v["n_finite"] is not None else f"n {v['n']}"
            )
            mean = f"  mean {_show(v['mean'])}" if v["mean"] is not None else ""
            span = f"  min {_show(v['min'])}  max {_show(v['max'])}" if v["n_finite"] else ""
            print(f"    {counts}{span}{mean}")
        if "sample" in v:
            shown = ", ".join(_show(x) for x in v["sample"]) or "(no finite values)"
            extra = (
                f"  ({len(v['sample']) - 1} of {v['sample_of']})" if v["sample_truncated"] else ""
            )
            print(f"    sample: {shown}{extra}")
    if omitted:
        listed = ", ".join(omitted[:_MAX_NAMES]) + (" …" if len(omitted) > _MAX_NAMES else "")
        print(f"  … {len(omitted)} more, not summarized (pass --var NAME): {listed}")
    if attrs:
        print("\nAttributes:")
        for key, val in attrs.items():
            print(f"  {key}: {val}")


if __name__ == "__main__":
    inspect_zarr()
