# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = [
#   "weather-skills-core>=0.4.2",
#   "numpy",
#   "rasterio",
#   "xarray",
# ]
# ///
"""Fetch CHIRPS v3 daily rainfall from the CHC data server as a weather-skills Zarr."""

from __future__ import annotations

import re
import shutil
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import numpy as np
import xarray as xr
from weather_skills_core import DataError, UsageError, weather_skill
from weather_skills_core.cf import stamp_cf_attrs
from weather_skills_core.decorator import prepare_dataset_output
from weather_skills_core.units import stamp_data_interval

# Auto-populated by the version-bump CI workflow. Do not edit manually.
_SKILL_VERSION = "0.0.4"

CHC_BASE = "https://data.chc.ucsb.edu/products/CHIRPS/v3.0/daily"
# Final: validated sat record (IMERG-timed days), cloud-optimized GeoTIFFs.
FINAL_DIR = f"{CHC_BASE}/final/sat/cogs/{{year}}/"
FINAL_FILE = "chirps-v3.0.sat.{day:%Y.%m.%d}.cog"
# Preliminary: the days after the last final day.
PRELIM_DIR = f"{CHC_BASE}/prelim/sat/{{year}}/"
PRELIM_FILE = "chirps-v3.0.prelim.{day:%Y.%m.%d}.tif"
FINAL_START = date(1998, 1, 1)
PRELIM_START = date(2025, 1, 1)
NODATA = -9999.0
# The global 0.05° grid: 7200 x 2400 cells from 180°W, 60°N.
RES = 0.05
WEST, NORTH, WIDTH, HEIGHT = -180.0, 60.0, 7200, 2400
DEFAULT_WORKERS = 4
_HTTP_TIMEOUT = 60
_GDAL_ENV = {
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    "GDAL_HTTP_MAX_RETRY": "3",
    "GDAL_HTTP_CONNECTTIMEOUT": "20",
    "GDAL_HTTP_TIMEOUT": "60",
}


def _latest_day(folder: str, start: date) -> date | None:
    """Newest day listed in this year's (else last year's) folder of a product."""
    this_year = datetime.now(UTC).year
    for year in (this_year, this_year - 1):
        if year < start.year:
            return None
        url = folder.format(year=year)
        try:
            with urllib.request.urlopen(url, timeout=_HTTP_TIMEOUT) as resp:
                listing = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                continue
            raise DataError(f"listing {url} failed: HTTP {exc.code} {exc.reason}") from None
        except urllib.error.URLError as exc:
            raise DataError(f"listing {url} failed: {exc.reason}") from None
        days = re.findall(r"\.(\d{4})\.(\d{2})\.(\d{2})\.(?:cog|tif)\"", listing)
        if days:
            return max(date(int(y), int(m), int(d)) for y, m, d in days)
    return None


def _read_day(url: str, rows: slice, cols: slice) -> np.ndarray:
    """One day's rainfall over the window, ocean as NaN."""
    import rasterio
    from rasterio.windows import Window

    window = Window(cols.start, rows.start, cols.stop - cols.start, rows.stop - rows.start)
    try:
        with rasterio.Env(**_GDAL_ENV), rasterio.open(f"/vsicurl/{url}") as src:
            values = src.read(1, window=window)
    except rasterio.errors.RasterioIOError as exc:
        # A day missing before the latest published one is a gap in the record: never filled.
        raise DataError(f"cannot read {url} ({exc}); not writing a record with a gap.") from None
    values[values == NODATA] = np.nan
    return values


@weather_skill(
    name="chirps-fetch",
    version=_SKILL_VERSION,
)
@weather_skill.argument("--start-time", required=True)
@weather_skill.argument("--end-time", required=True)
@weather_skill.argument("--bbox")
@weather_skill.argument(
    "--workers",
    type=int,
    default=DEFAULT_WORKERS,
    help="Days read at once (default 4).",
)
@weather_skill.argument(
    "--probe-latest",
    nargs="?",
    const="",
    metavar="IDENT",
    probe=True,
    help=(
        "Print the latest published YYYY-MM-DD (final or preliminary) on stdout and exit. "
        "Does not download fields. Takes no IDENT."
    ),
)
def fetch(start_time, end_time, bbox, workers, probe_latest, **kwargs):
    """Fetch CHIRPS v3 daily rainfall from the CHC data server as a weather-skills Zarr."""
    final_last = _latest_day(FINAL_DIR, FINAL_START)
    prelim_last = _latest_day(PRELIM_DIR, PRELIM_START)
    if final_last is None and prelim_last is None:
        raise DataError(f"no CHIRPS days listed under {CHC_BASE}")
    latest = max(day for day in (final_last, prelim_last) if day is not None)

    if probe_latest is not None:
        if probe_latest:
            raise UsageError(f"--probe-latest takes no argument (got {probe_latest!r}).")
        product = "final" if latest == final_last else f"preliminary; final through {final_last}"
        print(f"latest={latest.isoformat()} ({product})", file=sys.stderr)
        print(latest.isoformat())
        return

    if start_time < FINAL_START:
        raise UsageError(
            f"--start-time {start_time} is before the CHIRPS final sat record, which starts "
            f"{FINAL_START}."
        )
    if end_time < start_time:
        raise UsageError(f"--end-time {end_time} is before --start-time {start_time}.")
    if start_time > latest:
        raise UsageError(
            f"no CHIRPS day published in {start_time}..{end_time}; the latest is {latest}."
        )
    if end_time > latest:
        print(
            f"WARNING: CHIRPS is published through {latest}; writing {start_time}..{latest} "
            f"of the requested {start_time}..{end_time} (not padded).",
            file=sys.stderr,
        )
        end_time = latest

    # Cells whose centres fall inside the bbox, edges inclusive.
    lats = NORTH - RES / 2 - RES * np.arange(HEIGHT)
    lons = WEST + RES / 2 + RES * np.arange(WIDTH)
    if bbox is None:
        rows, cols = slice(0, HEIGHT), slice(0, WIDTH)
    else:
        north, west, south, east = bbox
        # shortcut: no antimeridian-crossing boxes; split the request if one is needed.
        if west > east:
            raise UsageError(
                f"--bbox west {west:g} > east {east:g}: boxes across 180° are not supported."
            )
        row_idx = np.flatnonzero((lats <= north + 1e-9) & (lats >= south - 1e-9))
        col_idx = np.flatnonzero((lons >= west - 1e-9) & (lons <= east + 1e-9))
        if row_idx.size == 0 or col_idx.size == 0:
            raise UsageError(f"--bbox {north:g}/{west:g}/{south:g}/{east:g} holds no CHIRPS cells.")
        rows = slice(int(row_idx[0]), int(row_idx[-1]) + 1)
        cols = slice(int(col_idx[0]), int(col_idx[-1]) + 1)

    days = [start_time + timedelta(n) for n in range((end_time - start_time).days + 1)]
    urls = [
        FINAL_DIR.format(year=day.year) + FINAL_FILE.format(day=day)
        if final_last is not None and day <= final_last
        else PRELIM_DIR.format(year=day.year) + PRELIM_FILE.format(day=day)
        for day in days
    ]
    n_final = sum("/final/" in url for url in urls)
    ranges = []
    if n_final:
        ranges.append(f"final {days[0]}..{days[n_final - 1]}")
    if n_final < len(days):
        ranges.append(f"preliminary {days[n_final]}..{days[-1]}")
    products = ", ".join(ranges)
    print(f"Fetching CHIRPS from {CHC_BASE}: {products}", file=sys.stderr)

    # Read and write a window of days at a time: about 2**25 values (128 MB of float32).
    out = kwargs["output"]
    cells = (rows.stop - rows.start) * (cols.stop - cols.start)
    window = max(1, min(366, 2**25 // cells))
    lat = lats[rows][::-1]
    lon = lons[cols]
    try:
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for i in range(0, len(days), window):
                chunk = list(pool.map(lambda url: _read_day(url, rows, cols), urls[i : i + window]))
                # Rows run north to south in the files; the output is south to north.
                values = np.stack(chunk)[:, ::-1, :]
                ds = xr.Dataset(
                    {"precip": (("time", "latitude", "longitude"), values)},
                    coords={
                        "time": np.array(days[i : i + window], dtype="datetime64[ns]"),
                        "latitude": lat,
                        "longitude": lon,
                    },
                )
                ds["precip"].attrs.update(
                    units="mm day-1",
                    standard_name="lwe_precipitation_rate",
                    long_name="CHIRPS daily precipitation",
                )
                ds.attrs.update(
                    Conventions="CF-1.13",
                    weather_skills_source="chirps",
                    retrieved_from=CHC_BASE,
                    chirps_products=products,
                )
                stamp_cf_attrs(ds)
                ds = prepare_dataset_output(stamp_data_interval(ds, period="1 day"))
                if i == 0:
                    ds.to_zarr(out, mode="w", consolidated=False)
                else:
                    ds.to_zarr(out, mode="a", append_dim="time", consolidated=False)
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    return out


if __name__ == "__main__":
    fetch()
