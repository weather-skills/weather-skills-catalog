# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "fsspec",
#   "aiohttp",
#   "dask",
#   "pandas",
# ]
# ///
"""Fetch a precomputed daily climatology (mean and standard deviation) laid onto a date range as a weather-skills Zarr."""
# Source dims: ``init_time``, ``prediction_timedelta``, ``lat``, ``lon`` — 1904
# init dates (a leap year, so day-of-year always covers 1..366). Pipeline:
# select one ``--prediction-timedelta`` lead (``time = init_time + lead``),
# then expand onto every
# day in ``--start-time``/``--end-time``, repeating rows across years as needed.
# ``--max-lead`` or ``--like-forecast`` instead keep ``time = init_time`` and put the
# leads on a ``step`` axis, so each requested date is an init date.

from __future__ import annotations

import sys

import numpy as np
import pandas as pd
import pint_xarray
import xarray as xr
from weather_skills_core import DataError, UsageError, weather_skill
from weather_skills_core.cf import stamp_cf_attrs
from weather_skills_core.standard_dataset import detect_spatial_dims
from weather_skills_core.standard_utils import bbox_subset
from weather_skills_core.units import (
    AGGREGATION_PERIOD_ATTR,
    stamp_data_interval,
    to_standard_units,
)

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.19"

# Public GCS mirror. Object keys: climatologies/<dataset>_<variable>_1d.zarr
_BUCKET = "sheerwater-public-datalake"
_GCS_MEDIA = f"https://storage.googleapis.com/{_BUCKET}"

# Valid --dataset ids — exactly the bucket's product prefix, no aliasing.
_DATASETS = ("imerg_final", "era5", "chirps", "ecmwf_ifs", "oisst", "gefs", "rfe")

# Some mirrors carry no units metadata at all (neither per-variable nor
# dataset-level), or a units string that isn't actually a parseable unit
# (e.g. gefs tmp2m's "avg. daily C") — known source units for those
# variables, hardcoded here.
_KNOWN_UNITS = {
    "sst": "degree_Celsius",
    "uwind10m": "m/s",
    "vwind10m": "m/s",
    "tmp2m": "degree_Celsius",
}


def _valid_units(units) -> bool:
    """True if ``units`` is a non-empty, pint-parseable unit string."""
    if not isinstance(units, str) or not units.strip():
        return False
    try:
        pint_xarray.pint.get_application_registry().parse_units(units)
        return True
    except Exception:  # noqa: BLE001 — any parse failure means "not usable"
        return False


_DEFAULT_VARIABLE = "precip"
_DEFAULT_LEAD_DAYS = 0


def _open_zarr_or_none(key: str) -> xr.Dataset | None:
    url = f"{_GCS_MEDIA}/{key}"
    try:
        # decode needed across zarr versions to get timedelta back.
        return xr.open_zarr(url, consolidated=True, decode_timedelta=True)
    except Exception:  # noqa: BLE001 — probing for existence, caller decides what's fatal
        return None


def _open_remote(dataset: str, variable: str) -> xr.Dataset:
    """Open the daily climatology; exit 1 listing the mirrored pairs if absent."""
    key = f"climatologies/{dataset}_{variable}_1d.zarr"
    daily = _open_zarr_or_none(key)
    if daily is None:
        # Most often the dataset/variable pair does not exist (e.g. era5 tmp2m).
        # List what the bucket does carry so the caller can pick a real pair.
        import json
        import urllib.request

        listing_url = (
            f"https://storage.googleapis.com/storage/v1/b/{_BUCKET}/o"
            "?prefix=climatologies/&delimiter=/"
        )
        try:
            with urllib.request.urlopen(listing_url, timeout=30) as resp:
                prefixes = json.load(resp).get("prefixes", [])
        except Exception:  # noqa: BLE001 — listing is a hint only
            prefixes = []
        pairs = []
        for prefix in prefixes:
            stem = prefix.removeprefix("climatologies/").removesuffix("_1d.zarr/")
            for ds_id in _DATASETS:
                if stem.startswith(ds_id + "_") and prefix.endswith("_1d.zarr/"):
                    pairs.append(f"--dataset {ds_id} --variable {stem[len(ds_id) + 1 :]}")
        hint = (
            "Available climatologies:\n  " + "\n  ".join(pairs)
            if pairs
            else "Could not list the bucket to show available pairs."
        )
        raise DataError(
            f"no climatology for --dataset {dataset} --variable {variable} "
            f"(gs://{_BUCKET}/{key} could not be opened).\n{hint}"
        )
    return daily


def _select_lead(clim: xr.Dataset, lead_days: int) -> xr.Dataset:
    """Select one --prediction-timedelta lead and realize valid time = init_time + lead."""
    available = clim["prediction_timedelta"].values.astype("timedelta64[D]").astype(int).tolist()
    if lead_days not in available:
        raise UsageError(
            f"--prediction-timedelta {lead_days} not in this climatology; "
            f"available (days): {sorted(available)}"
        )
    clim = clim.isel(prediction_timedelta=available.index(lead_days), drop=True)
    clim = clim.assign_coords(init_time=clim["init_time"] + np.timedelta64(lead_days, "D")).rename(
        {"init_time": "time"}
    )
    return clim


def _doy_1904(times) -> np.ndarray:
    """Day-of-year of the same month/day in the 1904 leap-year cycle.

    Not the date's own day-of-year: in a non-leap year Mar 1 is day 60, which in
    1904 is Feb 29, so every date from March on would take the previous day's row.
    """
    times = pd.DatetimeIndex(times)
    same_day = pd.to_datetime({"year": 1904, "month": times.month, "day": times.day})
    return same_day.dt.day_of_year.to_numpy()


def _expand_climatology(clim: xr.Dataset, start, end) -> xr.Dataset:
    """Broadcast day-of-year climatology onto every day in [start, end]."""
    doy = _doy_1904(clim["time"].values)
    if sorted(doy.tolist()) != list(range(1, 367)):
        raise DataError(
            "expected a full 1904 leap-year climatology (day_of_year 1..366 "
            f"exactly once); got {sorted(set(doy.tolist()))}"
        )

    clim = clim.assign_coords(day_of_year=("time", doy)).swap_dims({"time": "day_of_year"})
    clim = clim.drop_vars("time")

    target_dates = pd.date_range(start, end, freq="D")
    target_doy = xr.DataArray(_doy_1904(target_dates), dims="time", coords={"time": target_dates})
    expanded = clim.sel(day_of_year=target_doy)
    return expanded.drop_vars("day_of_year")


@weather_skill(name="clim-fetch", version=_SKILL_VERSION)
@weather_skill.argument(
    "--dataset",
    required=True,
    choices=list(_DATASETS),
    help="Climatology source id.",
)
@weather_skill.argument("--start-time")
@weather_skill.argument("--end-time")
@weather_skill.argument(
    "--variable",
    "-v",
    default=_DEFAULT_VARIABLE,
    help=(
        f"Climate variable used in the remote object key "
        f"{_BUCKET}/climatologies/<dataset>_<variable>_1d.zarr "
        f"(default: {_DEFAULT_VARIABLE}). Precipitation sources use the "
        "default; OISST SST requires --variable sst. Also used as a "
        "fallback name if the cached Zarr has no variable global attr."
    ),
)
@weather_skill.argument(
    "--prediction-timedelta",
    type=int,
    help=f"Forecast lead in whole days (default: {_DEFAULT_LEAD_DAYS}).",
)
@weather_skill.argument(
    "--max-lead",
    help=(
        "Every daily lead that ends by this one (28D: steps 0-27 days), on a "
        "step axis with each date an init date, laid out like a forecast."
    ),
)
@weather_skill.argument(
    "--like-forecast",
    help=(
        "Forecast Zarr to match: its init time(s) and daily steps, laid out "
        "the same way. Replaces --start-time, --end-time and the lead options."
    ),
)
@weather_skill.argument("--bbox")
def fetch(
    dataset,
    start_time,
    end_time,
    variable,
    prediction_timedelta,
    max_lead,
    like_forecast,
    bbox,
    **kwargs,
):
    """Fetch a precomputed daily climatology (mean and standard deviation) laid onto a date range as a weather-skills Zarr."""
    on_step = bool(like_forecast or max_lead)
    if like_forecast:
        if start_time or end_time or prediction_timedelta is not None or max_lead:
            raise UsageError(
                "--like-forecast sets the init dates and leads; drop --start-time, "
                "--end-time, --prediction-timedelta and --max-lead."
            )
        try:
            forecast = xr.open_zarr(like_forecast)
        except FileNotFoundError:
            raise UsageError(f"--like-forecast {like_forecast}: no such Zarr.") from None
        if not {"time", "step"} <= set(forecast.coords):
            raise UsageError(
                f"--like-forecast {like_forecast}: needs time and step coordinates, "
                "as a forecast fetch writes."
            )
        scalar_time = forecast["time"].ndim == 0
        inits = pd.DatetimeIndex(np.atleast_1d(forecast["time"].values))
        steps = pd.to_timedelta(np.atleast_1d(forecast["step"].values))
        start_time, end_time = inits.normalize().min(), inits.normalize().max()
    elif not (start_time and end_time):
        raise UsageError("Pass --start-time and --end-time, or --like-forecast.")
    elif max_lead:
        if prediction_timedelta is not None:
            raise UsageError("Pass one of --prediction-timedelta and --max-lead.")
        try:
            steps = pd.timedelta_range("0D", pd.Timedelta(max_lead), freq="1D")[:-1]
        except ValueError:
            raise UsageError(f"--max-lead {max_lead!r} is not a timedelta (28D, 672h)") from None
        if steps.empty:
            raise UsageError(f"--max-lead {max_lead!r} is shorter than one daily lead")
        inits = pd.date_range(start_time, end_time, freq="D")
        scalar_time = len(inits) == 1
    if on_step and (steps % pd.Timedelta("1D")).any():
        raise UsageError(f"steps must be whole days; got {list(steps)}")
    if prediction_timedelta is None:
        prediction_timedelta = _DEFAULT_LEAD_DAYS
    leads = (steps // pd.Timedelta("1D")).tolist() if on_step else prediction_timedelta
    print(
        f"clim-fetch: fetching {dataset!r} variable={variable!r} leads={leads} (days)",
        file=sys.stderr,
    )
    clim = _open_remote(dataset, variable)
    if on_step:
        try:
            clim = clim.sel(prediction_timedelta=steps.values)
        except KeyError:
            available = clim["prediction_timedelta"].values // np.timedelta64(1, "D")
            raise UsageError(
                f"leads {leads} (days) not all in this climatology; available: {available.tolist()}"
            ) from None
        clim = clim.rename({"init_time": "time", "prediction_timedelta": "step"})
    else:
        clim = _select_lead(clim, prediction_timedelta)

    semantic_name = clim.attrs.get("variable", variable)
    # The years the mirror averaged over, when it records them (not all do).
    base_period = {
        f"climatology_{key}": clim.attrs[key]
        for key in ("start_time", "end_time")
        if key in clim.attrs
    }
    if base_period:
        print(
            f"clim-fetch: the {dataset!r} mirror averaged over "
            f"{base_period.get('climatology_start_time', '?')} to "
            f"{base_period.get('climatology_end_time', '?')}.",
            file=sys.stderr,
        )
    else:
        print(
            f"clim-fetch: the {dataset!r} mirror does not record which years it averaged over.",
            file=sys.stderr,
        )
    mean_name, std_name = f"{semantic_name}_avg", f"{semantic_name}_std"
    lat_name, lon_name = detect_spatial_dims(clim)
    clim = clim.rename(
        {"avg": mean_name, "std": std_name, lat_name: "latitude", lon_name: "longitude"}
    )
    # Some mirrors (e.g. ecmwf_ifs) stamp units on the dataset, not per
    # variable; others (sst, wind components) have no units anywhere at all;
    # others (gefs tmp2m) stamp a units string that isn't actually a
    # parseable unit ("avg. daily C") -- all three fall back to the known
    # units hardcoded in _KNOWN_UNITS.
    global_units = clim.attrs.get("units")
    fallback_units = global_units if _valid_units(global_units) else _KNOWN_UNITS.get(semantic_name)
    for name in (mean_name, std_name):
        existing = clim[name].attrs.get("units")
        if _valid_units(existing):
            continue
        if fallback_units is None:
            raise UsageError(
                f"{name!r} has no usable units metadata (missing or unparseable "
                f"value {existing!r}, per-variable or dataset-level, and none "
                "hardcoded in _KNOWN_UNITS)."
            )
        clim[name].attrs["units"] = fallback_units
    if bbox is not None:
        clim = bbox_subset(clim, bbox)  # before unit conversion, which loads what it touches
    clim = to_standard_units(clim, variables=[mean_name, std_name])

    expanded = _expand_climatology(clim, start_time, end_time)
    if on_step:
        # Each init's date-of-year values, labelled with its own init time.
        expanded = expanded.sel(time=inits.normalize()).assign_coords(time=inits)
    expanded = expanded.load()
    expanded = expanded.drop_attrs(deep=False)

    # The mirrors keep no value for an init whose valid date runs past Dec 31,
    # so a lead of N days leaves Jan 1..Jan N empty. Never filled: say so.
    empty = expanded[mean_name].isnull().all(["latitude", "longitude"])
    if on_step:
        empty = empty.any("step")  # an init with any empty lead
    if empty.any():
        dates = pd.DatetimeIndex(expanded["time"].values[empty.values]).strftime("%Y-%m-%d")
        print(
            f"clim-fetch: WARNING: {len(dates)} of {expanded.sizes['time']} "
            f"{'inits have no climatology value anywhere in the grid at one or more leads' if on_step else 'dates have no climatology value anywhere in the grid'} "
            f"(left NaN, not filled): "
            f"{', '.join(dates)}",
            file=sys.stderr,
        )
    if on_step and scalar_time:
        expanded = expanded.isel(time=0)  # scalar time, as the forecast has it

    expanded.attrs.update(
        Conventions="CF-1.13",
        weather_skills_source=f"sheerwater-mirror:{dataset}",
        climatology_dataset=dataset,
        climatology_variable=semantic_name,
        climatology_prediction_timedelta_days=leads,
        **base_period,
    )
    for name in (mean_name, std_name):
        expanded[name].attrs[AGGREGATION_PERIOD_ATTR] = "1 day"
    stamp_cf_attrs(expanded)
    return stamp_data_interval(expanded, period="1 day", dim="step" if on_step else None)


if __name__ == "__main__":
    fetch()
