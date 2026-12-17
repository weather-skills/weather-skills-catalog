"""Tests for chirps-fetch (mocked CHC listings and reads; no live network)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest
import xarray as xr
from conftest import load_skill, run_skill

FINAL_LAST = date(2026, 10, 31)
PRELIM_LAST = date(2026, 11, 25)


@pytest.fixture
def mod(monkeypatch):
    mod = load_skill("chirps-fetch", "fetch")
    latest = {mod.FINAL_DIR: FINAL_LAST, mod.PRELIM_DIR: PRELIM_LAST}
    monkeypatch.setattr(mod, "_latest_day", lambda folder, start: latest[folder])
    return mod


def _fake_reads(mod, monkeypatch, missing=()):
    """Each day's value is its day of month (prelim days + 100); row 0 is the northernmost."""
    urls = []

    def read(url, rows, cols):
        urls.append(url)
        day = int(url.rsplit(".", 2)[-2])
        if any(f".{m:%Y.%m.%d}." in url for m in missing):
            raise mod.DataError(f"cannot read {url}; not writing a record with a gap.")
        shape = (rows.stop - rows.start, cols.stop - cols.start)
        values = np.full(shape, day + (100 if "prelim" in url else 0), dtype=np.float32)
        values[0, 0] = np.nan  # an ocean cell in the north-west corner
        return values

    monkeypatch.setattr(mod, "_read_day", read)
    return urls


def test_final_then_prelim_in_one_series(tmp_path, mod, monkeypatch, capsys):
    urls = _fake_reads(mod, monkeypatch)
    out = tmp_path / "out.zarr"
    run_skill(
        mod.fetch,
        "--start-time",
        "2026-10-30",
        "--end-time",
        "2026-11-02",
        "--bbox",
        "1/36/-1/37",
        "-o",
        str(out),
    )
    assert [u.rsplit("/", 1)[1] for u in urls] == [
        "chirps-v3.0.sat.2026.10.30.cog",
        "chirps-v3.0.sat.2026.10.31.cog",
        "chirps-v3.0.prelim.2026.11.01.tif",
        "chirps-v3.0.prelim.2026.11.02.tif",
    ]
    ds = xr.open_zarr(out)
    p = ds["precip"]
    assert p.dims == ("time", "latitude", "longitude")
    assert p.attrs["units"] == "mm day-1"
    assert ds.attrs["weather_skills_source"] == "chirps"
    products = "final 2026-10-30..2026-10-31, preliminary 2026-11-01..2026-11-02"
    assert ds.attrs["chirps_products"] == products
    assert products in capsys.readouterr().err
    assert p.values[:, 1, 1].tolist() == [30.0, 31.0, 101.0, 102.0]
    # Latitude ascends, so the file's north-west NaN lands in the last row.
    assert np.all(np.diff(ds["latitude"].values) > 0)
    assert np.isnan(p.values[0, -1, 0])
    # Cell centres inside the box, edges inclusive: 1.0 to -1.0 is 40 rows of 0.05°.
    assert ds.sizes["latitude"] == 40
    assert ds["latitude"].values[0] == pytest.approx(-0.975)
    assert ds["longitude"].values[0] == pytest.approx(36.025)


def test_end_past_latest_writes_available_days_and_warns(tmp_path, mod, monkeypatch, capsys):
    _fake_reads(mod, monkeypatch)
    out = tmp_path / "out.zarr"
    run_skill(
        mod.fetch,
        "--start-time",
        "2026-11-24",
        "--end-time",
        "2026-11-30",
        "--bbox",
        "1/36/-1/37",
        "-o",
        str(out),
    )
    ds = xr.open_zarr(out)
    assert ds.sizes["time"] == 2
    assert ds.attrs["chirps_products"] == "preliminary 2026-11-24..2026-11-25"
    assert "published through 2026-11-25" in capsys.readouterr().err


def test_a_missing_day_inside_the_range_fails_and_leaves_no_store(tmp_path, mod, monkeypatch):
    _fake_reads(mod, monkeypatch, missing=[date(2026, 10, 2)])
    out = tmp_path / "out.zarr"
    with pytest.raises(SystemExit) as exc:
        run_skill(
            mod.fetch,
            "--start-time",
            "2026-10-01",
            "--end-time",
            "2026-10-03",
            "--bbox",
            "1/36/-1/37",
            "-o",
            str(out),
        )
    assert exc.value.code == 1
    assert not out.exists()


def test_long_ranges_are_written_in_windows(tmp_path, mod, monkeypatch):
    _fake_reads(mod, monkeypatch)
    # 1000 x 1000 cells: 33 days per write, so 70 days take three appends.
    out = tmp_path / "out.zarr"
    run_skill(
        mod.fetch,
        "--start-time",
        "2026-08-01",
        "--end-time",
        "2026-10-09",
        "--bbox",
        "20/0/-29.95/49.95",
        "-o",
        str(out),
    )
    ds = xr.open_zarr(out)
    assert ds.sizes["time"] == 70
    assert ds.attrs["chirps_products"] == "final 2026-08-01..2026-10-09"
    assert ds["precip"].values[:, 1, 1].tolist() == [
        float(d.day) for d in ds["time"].values.astype("datetime64[D]").tolist()
    ]


@pytest.mark.parametrize(
    "args",
    [
        ["--start-time", "1997-12-31", "--end-time", "1998-01-02"],
        ["--start-time", "2026-11-26", "--end-time", "2026-11-30"],
        ["--start-time", "2026-10-01", "--end-time", "2026-10-02", "--bbox", "1/170/-1/-170"],
    ],
)
def test_requests_outside_the_record_exit_2(tmp_path, mod, monkeypatch, args):
    _fake_reads(mod, monkeypatch)
    with pytest.raises(SystemExit) as exc:
        run_skill(mod.fetch, *args, "-o", str(tmp_path / "out.zarr"))
    assert exc.value.code == 2


def test_probe_latest_names_the_product(mod, capsys):
    run_skill(mod.fetch, "--probe-latest")
    captured = capsys.readouterr()
    assert captured.out.strip() == "2026-11-25"
    assert "preliminary; final through 2026-10-31" in captured.err
