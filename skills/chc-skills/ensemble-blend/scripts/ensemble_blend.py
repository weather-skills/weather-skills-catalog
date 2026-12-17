# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "numpy",
#   "pint",
#   "pint-xarray",
#   "xarray",
# ]
# ///
"""Pool the members of several ensemble forecasts into one grand ensemble, weighted per model."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from weather_skills_core import Dataset, UsageError, weather_skill

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.4"

MEMBER_DIMS = ("number", "member", "realization")
NON_SPACE = ("number", "lead", "time", "step")
LEAD_KEY = re.compile(r"^(?:week|lead|step)?[ _-]?(\d+)$", re.IGNORECASE)
LABEL_SUFFIXES = ("_weekly", "_daily", "_monthly", "_init")
AUTO_MEMBER_CAP = 1000
# Default size: off the exact weighted pool by at most this much probability.
COPIES_TOLERANCE = 0.01


def _label_from_path(path):
    """Default model label: the file name up to _weekly / _daily / _monthly / _init."""
    stem = Path(path).name.removesuffix(".zarr").removesuffix(".zip")
    cut = min((stem.find(s) for s in LABEL_SUFFIXES if s in stem), default=len(stem))
    return stem[:cut] or stem


def _forecast_array(ds, variable, label):
    """One input -> (DataArray (number, lead, *space), lead dim name, init or None)."""
    from weather_skills_core.cf import auto_variable

    name = variable or auto_variable(ds)
    if not name or name not in ds.data_vars:
        raise UsageError(
            f"variable {name!r} not in {label}; available: {', '.join(map(str, ds.data_vars))}"
        )
    da = ds[name]
    member = next((d for d in MEMBER_DIMS if d in da.dims), None)
    if member is None:
        da = da.expand_dims(number=[0])
    elif member != "number":
        da = da.rename({member: "number"})

    init = None
    if "step" in da.dims:
        if "time" in da.dims:
            if da.sizes["time"] != 1:
                raise UsageError(f"{label} holds {da.sizes['time']} inits; select one init first")
            da = da.isel(time=0)
        if "time" in da.coords and da["time"].ndim == 0:
            init = da["time"].values
            da = da.drop_vars("time")
        lead_dim = "step"
    elif "time" in da.dims:
        lead_dim = "time"
    else:
        raise UsageError(
            f"{label} has no lead axis: it needs a `step` dim (leads from the init) or a "
            f"`time` dim (valid dates); dims are {list(da.dims)}"
        )
    da = da.rename({lead_dim: "lead"})
    # Members that are NaN everywhere are padding (a concat of different ensemble sizes).
    other = [d for d in da.dims if d != "number"]
    real = da.notnull().any(other).values if other else da.notnull().values
    if not real.any():
        raise UsageError(f"{label} has no data in {name!r}")
    da = da.isel(number=list(map(int, real.nonzero()[0])))
    return name, da, lead_dim, init


def _read_weights(weights, weight, labels, n_lead, lead_names):
    """Target weights as an array (lead, model), not yet renormalised for missing models."""
    import numpy as np

    if weights is not None and weight:
        raise UsageError("pass --weights or --weight, not both")
    table = None
    if weights is not None:
        text = weights.strip()
        if not text.startswith("{"):
            path = Path(weights)
            if not path.is_file():
                raise UsageError(f"--weights {weights}: no such file, and not JSON text")
            text = path.read_text(encoding="utf-8")
        try:
            table = json.loads(text)
        except json.JSONDecodeError as exc:
            raise UsageError(f"--weights is not valid JSON: {exc}") from None
        if not isinstance(table, dict) or not table:
            raise UsageError('--weights must be a JSON object such as {"ecmwf": 0.6, "gefs": 0.4}')
    elif weight:
        table = {}
        for item in weight:
            key, sep, value = item.partition("=")
            try:
                table[key.strip()] = float(value)
            except ValueError:
                sep = ""
            if not sep or not key.strip():
                raise UsageError(f"--weight expects NAME=W, got {item!r}")

    if table is None:
        return np.ones((n_lead, len(labels))), "equal"

    if all(isinstance(v, dict) for v in table.values()):
        per_lead = {}
        for key, entry in table.items():
            match = LEAD_KEY.match(str(key).strip())
            if not match or not 1 <= int(match.group(1)) <= n_lead:
                raise UsageError(
                    f"--weights key {key!r} is not a lead of the blend; use {lead_names[0]} to "
                    f"{lead_names[-1]} (1-based positions along the lead axis)"
                )
            per_lead[int(match.group(1)) - 1] = entry
        missing = [lead_names[i] for i in range(n_lead) if i not in per_lead]
        if missing:
            raise UsageError(
                f"--weights has no entry for {', '.join(missing)}; add them, or select the "
                "covered leads from the inputs first"
            )
        entries = [per_lead[i] for i in range(n_lead)]
    elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in table.values()):
        entries = [table] * n_lead
    else:
        raise UsageError(
            '--weights must map model -> weight ({"ecmwf": 0.6}) or lead -> that '
            '({"week1": {"ecmwf": 0.6, ...}, ...}), not a mix'
        )

    known = set(labels)
    w = np.zeros((n_lead, len(labels)))
    for i, entry in enumerate(entries):
        unknown = sorted(set(entry) - known)
        if unknown:
            raise UsageError(
                f"--weights names {unknown} but the inputs are labelled {labels}; pass "
                "--label in -i order to match the weights"
            )
        for j, label in enumerate(labels):
            value = float(entry.get(label, 0.0))
            if not np.isfinite(value) or value < 0:
                raise UsageError(f"weight for {label} must be a number >= 0, got {value}")
            w[i, j] = value
    unused = [lab for j, lab in enumerate(labels) if not w[:, j].any()]
    if unused:
        print(f"Note: {unused} have no weight in --weights and are left out.", file=sys.stderr)
    return w, "given"


def _slot_counts(n_slots, w):
    """Slots per model for one lead: n_slots x w, rounded by largest remainder."""
    import numpy as np

    exact = n_slots * w
    count = np.floor(exact).astype(int)
    order = np.argsort(-(exact - count), kind="stable")
    count[order[: n_slots - count.sum()]] += 1
    return count


def _copies_error(n_slots, w, sizes):
    """Upper bound on |P(copies) - P(exact pool)| for any event, over all leads.

    Two parts: a model's share off its weight (rounding to whole slots), and the
    probability on members that get one copy more or less than the rest of their model.
    """
    import numpy as np

    worst = 0.0
    for wi in w:
        count = _slot_counts(n_slots, wi)
        rest = count % sizes
        uneven = np.minimum(rest, sizes - rest).sum() / n_slots
        worst = max(worst, uneven + float(np.abs(count / n_slots - wi).max()))
    return worst


def _auto_size(w, sizes, lossless):
    """Smallest size from `lossless` up whose copies are within COPIES_TOLERANCE, else the best."""
    errors = {m: _copies_error(m, w, sizes) for m in range(lossless, AUTO_MEMBER_CAP + 1)}
    good = [m for m, err in errors.items() if err <= COPIES_TOLERANCE]
    return good[0] if good else min(errors, key=lambda m: (round(errors[m], 9), m))


def _allocate(n_slots, w, sizes, rng):
    """Slots per model (largest remainder), then the member index of every slot."""
    import numpy as np

    count = _slot_counts(n_slots, w)
    picks = []
    for k, (n, size) in enumerate(zip(count, sizes, strict=True)):
        if n == 0:
            continue
        rounds, rest = divmod(int(n), int(size))
        members = np.concatenate(
            [np.tile(np.arange(size), rounds), np.sort(rng.choice(size, rest, replace=False))]
        )
        picks.append((k, np.sort(members)))
    return count, picks


@weather_skill(name="ensemble-blend", version=_SKILL_VERSION)
@weather_skill.argument(
    "-i",
    "--input",
    type=Dataset("any"),
    action="append",
    required=True,
    help="Ensemble forecast Zarr, one per model (repeat, at least twice).",
)
@weather_skill.argument(
    "--label",
    action="append",
    help="Model name per -i, in order, as used in --weights (default: file name).",
)
@weather_skill.argument(
    "--weights",
    help="JSON file or text: {model: w} or {week1: {model: w}, ...} (default: equal).",
)
@weather_skill.argument(
    "--weight",
    action="append",
    metavar="NAME=W",
    help="Fixed weight for one model at every lead (repeat), instead of --weights.",
)
@weather_skill.argument("--variable", "-v", help="Variable to blend (default: auto per input).")
@weather_skill.argument(
    "--method",
    choices=["copies", "weighted"],
    default="copies",
    help="copies: equal-weight members, repeated per weight (default); "
    "weighted: every member once with member_weight.",
)
@weather_skill.argument(
    "--members",
    type=int,
    help="copies: size of the blended ensemble (default: the smallest that keeps every member "
    f"and every probability within {COPIES_TOLERANCE} of the exact pool, at most "
    f"{AUTO_MEMBER_CAP}).",
)
@weather_skill.argument(
    "--seed",
    type=int,
    default=0,
    help="copies: seed for choosing the members that get one extra copy (default 0).",
)
def ensemble_blend(ds, label, weights, weight, variable, method, members, seed, **kwargs):
    """Pool the members of several ensemble forecasts into one grand ensemble, weighted per model."""
    # Each member of model k counts w_k / N_k. --method copies writes an ordinary
    # equal-weight ensemble in which members repeat in proportion to that weight;
    # --method weighted writes every member once with a member_weight coordinate.
    import numpy as np
    import pint
    import pint_xarray
    import xarray as xr
    from weather_skills_core.decorator import INPUT_PATH_ATTR
    from weather_skills_core.units import dequantify_dataset, variable_units

    if len(ds) < 2:
        raise UsageError("pass at least two -i forecasts to blend")
    if members is not None and members < 1:
        raise UsageError(f"--members must be at least 1, got {members}")
    if method == "weighted" and members is not None:
        raise UsageError("--members goes with --method copies")

    if label:
        if len(label) != len(ds):
            raise UsageError(f"--label given {len(label)} times for {len(ds)} -i inputs")
        labels = [lab.strip() for lab in label]
    else:
        labels = [
            _label_from_path(d.attrs.get(INPUT_PATH_ATTR, f"input{i}")) for i, d in enumerate(ds)
        ]
    if len(set(labels)) != len(labels):
        raise UsageError(f"model labels repeat: {labels}; pass --label once per -i")

    # ── Each model as (number, lead, *space), in the first model's units ──
    arrays, inits, lead_dims, var_names = [], {}, set(), []
    for lab, d in zip(labels, ds, strict=True):
        name, da, lead_dim, init = _forecast_array(d, variable, lab)
        var_names.append(name)
        lead_dims.add(lead_dim)
        if init is not None:
            inits[lab] = str(np.datetime_as_string(init, unit="m"))
        arrays.append(da)
    if len(lead_dims) > 1:
        raise UsageError(
            "some inputs are on `step` (leads) and others on `time` (valid dates); put them "
            "all on one (step-to-time)"
        )
    lead_dim = lead_dims.pop()

    units = variable_units(arrays[0])
    for j, da in enumerate(arrays):
        u = variable_units(da)
        if bool(u) != bool(units):
            raise UsageError(
                f"{labels[j]} units={u!r} but {labels[0]} units={units!r}; every input needs units"
            )
        if u and da.pint.units is not None and j > 0:
            try:
                arrays[j] = da.pint.to(arrays[0].pint.units)
            except (pint.DimensionalityError, pint_xarray.errors.PintExceptionGroup):
                raise UsageError(
                    f"{labels[j]} ({u}) cannot be converted to {labels[0]}'s {units}; put the "
                    "inputs on one basis first (a total against a rate needs convert-to-totals)"
                ) from None
    template_attrs = dict(arrays[0].attrs)
    for j, da in enumerate(arrays):
        if da.pint.units is not None:
            # The units string as written on output (mm, not pint's millimeter).
            da = dequantify_dataset(da.to_dataset(name="v"))["v"]
        if j == 0:
            units = da.attrs.get("units") or units
        arrays[j] = da.astype("float32").drop_attrs()

    space = [d for d in arrays[0].dims if d not in ("number", "lead")]
    for lab, da in zip(labels, arrays, strict=True):
        if sorted(d for d in da.dims if d not in ("number", "lead")) != sorted(space):
            raise UsageError(
                f"{lab} has dims {list(da.dims)} but {labels[0]} has {list(arrays[0].dims)}; "
                "every input needs the same spatial dims"
            )
    try:
        xr.align(*[a.isel(number=0, lead=0, drop=True) for a in arrays], join="exact")
    except ValueError:
        raise UsageError(
            "the inputs are not on one grid (or station set); regrid them onto one first, "
            "e.g. coarsen --reference-grid"
        ) from None

    # One lead axis: every lead any model has. A model without a lead sits it out.
    aligned = xr.align(*arrays, join="outer", exclude=["number", *space])
    arrays = [a.transpose("number", "lead", *space) for a in aligned]
    lead_values = arrays[0]["lead"].values
    n_lead = len(lead_values)
    weekly = str(template_attrs.get("aggregation_period", "")).replace(" ", "") in (
        "7day",
        "7days",
        "1week",
    )
    lead_names = [f"{'week' if weekly else 'lead'}{i + 1}" for i in range(n_lead)]
    present = np.array(
        [[bool(a.isel(lead=i).notnull().any()) for a in arrays] for i in range(n_lead)]
    )

    target, source = _read_weights(weights, weight, labels, n_lead, lead_names)
    w = np.where(present, target, 0.0)
    for i in range(n_lead):
        sitting_out = [
            lab for j, lab in enumerate(labels) if target[i, j] > 0 and not present[i, j]
        ]
        if sitting_out:
            print(
                f"Note: {sitting_out} have no data at {lead_names[i]}; the other weights there "
                "are scaled up to sum to 1.",
                file=sys.stderr,
            )
    total = w.sum(axis=1, keepdims=True)
    empty = [lead_names[i] for i in range(n_lead) if total[i, 0] == 0]
    if empty:
        raise UsageError(
            f"no model with weight > 0 has data at {', '.join(empty)}; select the leads the "
            "weighted models cover first"
        )
    w = w / total
    keep = [j for j in range(len(labels)) if w[:, j].any()]
    labels = [labels[j] for j in keep]
    arrays = [arrays[j] for j in keep]
    w = w[:, keep]
    sizes = np.array([a.sizes["number"] for a in arrays])

    blend_weights = {
        lead_names[i]: {lab: round(float(w[i, j]), 6) for j, lab in enumerate(labels)}
        for i in range(n_lead)
    }
    name = var_names[0]
    space_coords = {d: arrays[0][d] for d in space}
    var_attrs = {k: v for k, v in template_attrs.items() if k != "units"}
    var_attrs["long_name"] = f"{template_attrs.get('long_name', name)} (grand ensemble)"
    if units:
        var_attrs["units"] = units

    if method == "weighted":
        values = xr.concat(
            [a.assign_coords(number=np.arange(a.sizes["number"])) for a in arrays],
            dim="number",
            coords="minimal",
            compat="override",
        )
        n_total = int(sizes.sum())
        member_weight = np.concatenate(
            [np.repeat(w[:, j : j + 1] / sizes[j], sizes[j], axis=1) for j in range(len(labels))],
            axis=1,
        )
        values = values.assign_coords(
            number=np.arange(n_total),
            member_weight=(("lead", "number"), member_weight.astype("float64")),
            source_model=("number", np.repeat(labels, sizes)),
            source_member=("number", np.concatenate([np.arange(s) for s in sizes])),
        )
        values["member_weight"].attrs = {
            "long_name": "weight of each member in the grand ensemble (sums to 1 per lead)",
            "units": "1",
        }
        summary = f"weighted: {n_total} members"
    else:
        lossless = int(np.ceil(np.max(np.where(w > 0, sizes / np.where(w > 0, w, 1), 0)) - 1e-9))
        n_slots = members
        if n_slots is None:
            if lossless > AUTO_MEMBER_CAP:
                n_slots = AUTO_MEMBER_CAP
                print(
                    f"Note: keeping every member needs {lossless} members; using "
                    f"{AUTO_MEMBER_CAP}, so some members of low-weight models are left out.",
                    file=sys.stderr,
                )
            else:
                n_slots = _auto_size(w, sizes, lossless)
        elif n_slots < lossless:
            print(
                f"Note: --members {n_slots} is below {lossless}, the size that keeps every "
                "member; some members are left out.",
                file=sys.stderr,
            )
        per_lead, src_model, src_member, realised = [], [], [], np.zeros_like(w)
        for i in range(n_lead):
            rng = np.random.default_rng(seed)
            count, picks = _allocate(n_slots, w[i], sizes, rng)
            realised[i] = count / n_slots
            parts = [arrays[k].isel(lead=[i], number=idx) for k, idx in picks]
            for part in parts:
                part["number"] = np.arange(part.sizes["number"])
            lead_block = xr.concat(parts, dim="number", coords="minimal", compat="override")
            per_lead.append(lead_block.assign_coords(number=np.arange(n_slots)))
            src_model.append(np.concatenate([[labels[k]] * len(idx) for k, idx in picks]))
            src_member.append(np.concatenate([idx for _, idx in picks]))
        values = xr.concat(per_lead, dim="lead", coords="minimal", compat="override")
        values = values.assign_coords(
            source_model=(("lead", "number"), np.array(src_model)),
            source_member=(("lead", "number"), np.array(src_member)),
        )
        off = float(np.abs(realised - w).max())
        summary = f"copies: {n_slots} equal-weight members (model weights within {off:.3f}"
        if n_slots >= lossless:
            err = _copies_error(n_slots, w, sizes)
            summary += f"; any probability within {err:.3f} of the exact weighted pool"
            out_error = err
        else:
            summary += "; some members left out"
            out_error = None
        summary += ")"

    values["source_model"].attrs = {"long_name": "model the member comes from"}
    values["source_member"].attrs = {"long_name": "member number within its model"}
    values = values.rename({"lead": lead_dim}).assign_coords({lead_dim: lead_values})
    if lead_dim == "step" and inits:
        values = values.assign_coords(time=np.datetime64(next(iter(inits.values()))))
    values = values.transpose("number", lead_dim, *space).assign_coords(space_coords)
    values.attrs = var_attrs
    out = values.to_dataset(name=name)
    out.attrs.update(
        ensemble_blend_method=method,
        ensemble_blend_weights=json.dumps(blend_weights),
        ensemble_blend_weight_source=source,
        ensemble_blend_members=json.dumps(dict(zip(labels, map(int, sizes), strict=True))),
    )
    if method == "copies" and out_error is not None:
        out.attrs["ensemble_blend_max_probability_error"] = round(out_error, 6)
    if inits:
        out.attrs["ensemble_blend_inits"] = json.dumps(inits)
        if len(set(inits.values())) > 1:
            print(f"Note: the inputs have different inits: {inits}.", file=sys.stderr)

    print(f"ensemble-blend {summary}", file=sys.stderr)
    for i in range(n_lead):
        row = ", ".join(f"{lab} {w[i, j]:.2f} ({sizes[j]} members)" for j, lab in enumerate(labels))
        print(f"  {lead_names[i]}: {row}", file=sys.stderr)
    return out


if __name__ == "__main__":
    ensemble_blend()
