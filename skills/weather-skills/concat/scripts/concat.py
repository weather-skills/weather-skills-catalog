# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
# ]
# ///
"""Join two or more Zarrs into one along a named dimension."""

import numpy as np
from weather_skills_core import Dataset, UsageError, weather_skill
from weather_skills_core.decorator import INPUT_PATH_ATTR
from weather_skills_core.standard_dataset import ALIASES, names_for
from weather_skills_core.units import AGGREGATION_COVERAGE_COORD as COVERAGE

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.14"


def _coerce(values):
    """Turn --coords strings into int, float or datetime64 values; keep the rest as strings."""
    out = []
    for v in values:
        try:
            out.append(int(v))
        except ValueError:
            try:
                out.append(float(v))
            except ValueError:
                try:
                    out.append(np.datetime64(v, "ns"))
                except ValueError:
                    out.append(v)
    return out


@weather_skill(
    name="concat",
    version=_SKILL_VERSION,
)
@weather_skill.argument(
    "-i",
    "--input",
    type=Dataset("any"),
    action="append",
    required=True,
    help="Input Zarr; repeat once per input (at least two), in output order",
)
@weather_skill.argument(
    "--dim",
    required=True,
    help="Dim to join along: an existing dim on every input, or a new dim on none",
)
@weather_skill.argument(
    "--coords",
    help="Comma-separated labels for a new --dim, one per input (e.g. ecmwf,gefs); "
    "numbers and dates are parsed as such",
)
def concat(ds, dim, coords, **kwargs):
    """Join two or more Zarrs into one along a named dimension.

    If every input has --dim, its values are joined end to end (consecutive
    time windows, ensemble halves, adjacent lat/lon boxes); time axes come out
    sorted forward. If no input has --dim, it becomes a new dim with one entry
    per input, labelled by --coords. The inputs must otherwise match: same
    variables, data_interval, aggregation_period, calendar, and every other
    coordinate. concat stops with an error rather than pad a mismatch with NaN.
    """
    import pint
    import xarray as xr

    # Repeat -i/--input per store. nargs="+" would treat a second -i as a
    # replacement, so only the last input would be written.
    if not isinstance(ds, (list, tuple)) or len(ds) < 2:
        n = 1 if not isinstance(ds, (list, tuple)) else len(ds)
        raise UsageError(f"concat requires at least two --input paths (repeat -i), got {n}")
    dss = list(ds)
    # Errors name each input by position and the path it was given as.
    inputs = [f"input {i + 1} ({item.attrs[INPUT_PATH_ATTR]})" for i, item in enumerate(dss)]

    has_dim = [dim in item.dims for item in dss]
    if any(has_dim) and not all(has_dim):
        # select keeps a single value as a label (time=2026-01-05, no time dim). That
        # label says where the input goes, so restore it as a length-1 dim. An input with a
        # dim the others lack (a forecast's step, whose scalar time is its init) is not
        # restored: there the label is not a position along dim.
        shared = set().union(*(item.dims for item, has in zip(dss, has_dim, strict=True) if has))
        dss = [
            item.expand_dims(dim)
            if not has and dim in item.coords and item[dim].ndim == 0 and set(item.dims) <= shared
            else item
            for item, has in zip(dss, has_dim, strict=True)
        ]
        has_dim = [dim in item.dims for item in dss]
    if any(has_dim) and not all(has_dim):
        with_dim = ", ".join(n for n, has in zip(inputs, has_dim, strict=True) if has)
        without = ", ".join(n for n, has in zip(inputs, has_dim, strict=True) if not has)
        raise UsageError(
            f"{dim!r} is a dim on {with_dim} but not on {without}; concat needs it on all "
            f"inputs or none. Fix {without}: keep {dim!r} in the step that removed it, relabel "
            "a forecast by valid date with step-to-time, or reduce it away on every input"
        )
    if all(has_dim) and coords:
        raise UsageError(
            f"--coords labels a new dim; {dim!r} already exists on the inputs, so its own labels are kept. "
            f"To give your own labels, first reduce {dim!r} away (summarize-dim --dim {dim})"
        )

    # xr.concat pads a variable missing from some inputs with NaN, which looks
    # like missing data; refuse instead.
    names = [set(item.data_vars) for item in dss]
    if any(n != names[0] for n in names):
        missing = {
            label: sorted(set.union(*names) - n)
            for label, n in zip(inputs, names, strict=True)
            if n != set.union(*names)
        }
        raise UsageError(
            f"inputs carry different variables (missing: {missing}); every input needs the "
            "same variables (rename to match, or refetch with the same -v)"
        )

    # Mixing e.g. daily and weekly values on one axis would keep only the
    # first input's label, so refuse instead. A variable with no
    # aggregation_period was never aggregated, so each value covers its
    # data_interval: compare that instead, so obs aggregated to "1 day"
    # match a forecast that is natively daily.
    for key in ("data_interval", "aggregation_period"):
        for name in dss[0].data_vars:
            seen = {
                str(item[name].attrs.get(key, item[name].attrs.get("data_interval")))
                for item in dss
                if name in item.data_vars
            }
            if len(seen) > 1:
                raise UsageError(f"{name!r} has different {key} across inputs: {sorted(seen)}")

    # A standard and a model calendar (noleap, 360_day) cannot share one axis.
    calendars = set()
    for item in dss:
        if dim in item.coords and item[dim].dtype.kind in "MO":
            try:
                calendars.add(item[dim].dt.calendar)
            except (AttributeError, TypeError):
                pass
    if len(calendars) > 1:
        raise UsageError(
            f"{dim!r} uses different calendars across inputs ({', '.join(sorted(calendars))}); "
            "put them on one calendar first with convert-calendar"
        )

    # Single-value labels, such as the time or step that select keeps.
    # If only some inputs have one (say valid_time), xr.concat would copy the
    # first input's value onto every input: a wrong date. Drop those labels.
    single_labels = [{c for c in item.coords if item[c].ndim == 0} for item in dss]
    on_every_input = set.intersection(*single_labels)
    on_some_inputs = set.union(*single_labels) - on_every_input
    dss = [item.drop_vars(on_some_inputs & set(item.coords)) for item in dss]

    if not all(has_dim):
        if coords:
            vals = _coerce([c.strip() for c in coords.split(",")])
            if len(vals) != len(dss):
                raise UsageError(f"--coords len {len(vals)} != inputs {len(dss)}")
            dss = [d.expand_dims({dim: [v]}) for d, v in zip(dss, vals, strict=True)]
        else:
            dss = [d.expand_dims(dim) for d in dss]

    # convert-to-totals drops aggregation_coverage once every interval is complete, so an
    # input without it is complete: give it coverage 1 when others carry coverage.
    if any(COVERAGE in item.coords for item in dss):
        dss = [
            item
            if COVERAGE in item.coords
            else item.assign_coords({COVERAGE: (dim, [1.0] * item.sizes[dim])})
            for item in dss
        ]

    # Units that cannot share one axis (mm against a dimensionless weight). Compatible
    # units (mm hr-1 and mm day-1) are fine: xr.concat converts them to the first input's.
    for name in dss[0].data_vars:
        units = [getattr(item[name].data, "units", None) for item in dss]
        groups = {}
        for i, u in enumerate(units):
            groups.setdefault(str(getattr(u, "dimensionality", None)), []).append(i)
        if len(groups) == 1:
            continue
        listing = "; ".join(
            f"{label}: {'no units' if u is None else 'dimensionless' if u.dimensionless else f'{u:~}'}"
            for label, u in zip(inputs, units, strict=True)
        )
        # With two kinds of units, the input to fix is the dimensionless one (a multiply or
        # a probability that lost its units), else the one fewer inputs share.
        small, big = sorted(groups.values(), key=len)[:2]
        odd = groups.get("dimensionless") or (small if len(small) < len(big) else None)
        if len(groups) == 2 and odd:
            fix = (
                f"Fix {', '.join(inputs[i] for i in odd)}: it is not the same quantity as the "
                "others. Check the step that made it (a multiply by a field rather than a "
                "constant, or a probability or ratio), or convert it with unit-convert"
            )
        else:
            fix = (
                "Every input needs the same kind of quantity; convert them with unit-convert first"
            )
        raise UsageError(f"{name!r} units cannot share one axis ({listing}). {fix}")

    # join="exact": every other coordinate must match. The outer join pads a
    # mismatch with NaN instead, which looks like missing data.
    # coords="different": a single-value label that differs between inputs becomes a
    # label along dim.
    try:
        out = xr.concat(dss, dim=dim, join="exact", coords="different", compat="equals")
    except pint.DimensionalityError as exc:
        raise UsageError(f"inputs carry incompatible units: {exc}") from None
    except xr.AlignmentError as exc:
        hint = "Put them on one grid and window first: coarsen --reference-grid for lat/lon, select or clip-region to trim"
        # Name the first other dim whose labels differ, with each input's labels on it. A dim
        # only some inputs have is broadcast, so compare only the inputs that have it.
        for d in dict.fromkeys(d for item in dss for d in item.indexes if d != dim):
            idx = [item.indexes.get(d) for item in dss]
            present = [x for x in idx if x is not None]
            if all(x.equals(present[0]) for x in present):
                continue
            listing = "; ".join(
                f"{label}: "
                + ("not a dim" if x is None else str([str(v) for v in x.values[:4]]))
                + (f" .. {len(x)} labels" if x is not None and len(x) > 4 else "")
                for label, x in zip(inputs, idx, strict=True)
            )
            if all(x is not None and len(x) == 1 for x in idx):
                hint = (
                    f"Each input has one {d!r} label, so they cannot stack along {dim!r} as "
                    f"they are; to stack them along {d!r}, run concat with --dim {d}"
                )
            raise UsageError(
                f"inputs differ along {d!r}, not only along {dim!r} ({listing}). {hint}"
            ) from None
        raise UsageError(f"inputs differ along a dim other than {dim!r} ({exc}). {hint}") from None

    if dim in out.indexes:
        index = out.indexes[dim]
        if index.has_duplicates:
            dups = index[index.duplicated()].unique()
            raise UsageError(
                f"inputs overlap along {dim!r}: {[str(v) for v in dups[:5]]} appear more than once; "
                "keep only the new entries of one input with select (repeat --index)"
            )
        # Time axes run forward. Grid and level axes may run either way (latitude from north
        # to south) but not out of order. Other dims keep the input order.
        axis = ALIASES.get(dim, dim)
        temporal = axis in {"time", "init_time", "prediction_timedelta", "day_of_year"}
        spatial = axis in {"lat", "lon", "x", "y", "vertical"}
        if (temporal and not index.is_monotonic_increasing) or (
            spatial and not (index.is_monotonic_increasing or index.is_monotonic_decreasing)
        ):
            out = out.sortby(dim)
        # Boxes stitched along lat/lon with a gap between them leave an
        # irregular axis that clipping, regridding, and plotting assume away.
        if dim in names_for("lat") + names_for("lon") and out.sizes[dim] > 2:
            steps = np.abs(np.diff(out[dim].values.astype(float)))
            if not np.allclose(steps, steps[0], rtol=1e-3):
                raise UsageError(
                    f"stitched {dim!r} is not evenly spaced (steps {sorted({float(round(v, 6)) for v in steps})}); "
                    "the inputs leave a gap or sit on different grids"
                )
    return out


if __name__ == "__main__":
    concat()
