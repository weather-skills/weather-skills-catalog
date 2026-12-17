"""Correctness tests for inspect-zarr."""

import json

import numpy as np
import pytest
import xarray as xr
from conftest import load_skill, make_forecast, make_gridded, run_skill, write_zarr


@pytest.fixture(scope="module")
def inspect_zarr():
    return load_skill("inspect-zarr", "inspect_zarr").inspect_zarr


def test_human_prints_dims_and_coord_values(tmp_path, inspect_zarr, capsys):
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values")

    out = capsys.readouterr().out
    assert "time: 2" in out
    assert "latitude: 3" in out
    assert "longitude: 4" in out
    assert "1, 2, 3" in out
    assert "10, 11, 12, 13" in out
    assert "precip" in out
    assert "mm day-1" in out
    assert "finite 24/24" in out
    assert "min 1" in out
    assert "sample:" in out


def test_json_format(tmp_path, inspect_zarr, capsys):
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values", "--format", "json")

    payload = json.loads(capsys.readouterr().out)
    assert payload["dims"]["latitude"] == 3
    lats = next(c for c in payload["coords"] if c["name"] == "latitude")
    assert lats["values"] == [1.0, 2.0, 3.0]
    assert lats["truncated"] is False
    precip = next(v for v in payload["data_vars"] if v["name"] == "precip")
    assert precip["dims"] == ["time", "latitude", "longitude"]
    assert precip["n"] == 24
    assert precip["n_finite"] == 24
    assert precip["n_nan"] == 0
    assert precip["min"] == 1.0
    assert precip["max"] == 1.0
    assert precip["mean"] == 1.0
    assert precip["sample_truncated"] is False
    assert precip["sample"] == [1.0] * 24


def test_max_values_truncates(tmp_path, inspect_zarr, capsys):
    src = write_zarr(
        make_gridded(lons=tuple(float(i) for i in range(10, 20))),
        tmp_path / "in.zarr",
    )

    run_skill(inspect_zarr, "-i", str(src), "--max-values", "2")

    out = capsys.readouterr().out
    assert "…" in out
    assert "(10 values)" in out


def test_forecast_scalar_init_time(tmp_path, inspect_zarr, capsys):
    src = write_zarr(make_forecast(), tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--format", "json")

    payload = json.loads(capsys.readouterr().out)
    assert payload["dims"]["step"] == 3
    time = next(c for c in payload["coords"] if c["name"] == "time")
    assert time["size"] == 1
    assert "2026-01-01" in str(time["values"][0])


def test_accepts_precip_totals(tmp_path, inspect_zarr, capsys):
    ds = make_gridded()
    ds["precip"].attrs.update(
        units="mm",
        standard_name="lwe_thickness_of_precipitation_amount",
        cell_methods="time: sum",
    )
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src))

    assert "precip" in capsys.readouterr().out


def test_nan_counts_and_json_nulls(tmp_path, inspect_zarr, capsys):
    ds = make_gridded()
    ds["precip"].values[0, 0, 0] = np.nan
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values", "--format", "json")

    precip = next(
        v for v in json.loads(capsys.readouterr().out)["data_vars"] if v["name"] == "precip"
    )
    assert precip["n_nan"] == 1
    assert precip["n_finite"] == 23
    assert precip["min"] == 1.0
    assert len(precip["sample"]) == 24
    assert precip["sample"][0] is None


def test_small_sample_keeps_nan_in_place_along_coord(tmp_path, inspect_zarr, capsys):
    counties = ["kenya-baringo", "kenya-bomet", "kenya-kirinyaga", "kenya-kisii", "kenya-lamu"]
    ds = xr.Dataset(
        {"precip": ("admin_1", [12.8, 43.4, np.nan, 40.1, np.nan])},
        coords={"admin_1": counties},
    )
    ds["precip"].attrs["units"] = "mm"
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values", "--format", "json")

    out = json.loads(capsys.readouterr().out)
    labels = next(c for c in out["coords"] if c["name"] == "admin_1")["values"]
    sample = out["data_vars"][0]["sample"]
    assert [c for c, v in zip(labels, sample, strict=True) if v is None] == [
        "kenya-kirinyaga",
        "kenya-lamu",
    ]

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values")

    assert "sample: 12.8, 43.4, nan, 40.1, nan" in capsys.readouterr().out


def test_data_sample_truncates(tmp_path, inspect_zarr, capsys):
    src = write_zarr(
        make_gridded(n_time=5, lats=tuple(range(8)), lons=tuple(range(8))), tmp_path / "in.zarr"
    )

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values", "--max-values", "4")

    out = capsys.readouterr().out
    assert "finite 320/320" in out
    assert "…" in out
    assert "(4 of 320 cells)" in out


@pytest.mark.parametrize("n", ["0", "101"])
def test_max_values_out_of_range_is_refused(tmp_path, inspect_zarr, n):
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    with pytest.raises(SystemExit) as exc:
        run_skill(inspect_zarr, "-i", str(src), "--max-values", n)
    assert exc.value.code == 2


def test_max_values_cap_bounds_data_sample(tmp_path, inspect_zarr, capsys):
    src = write_zarr(
        make_gridded(n_time=4, lats=tuple(range(10)), lons=tuple(range(10))),
        tmp_path / "in.zarr",
    )

    run_skill(
        inspect_zarr,
        "-i",
        str(src),
        "--stats",
        "--values",
        "--format",
        "json",
        "--max-values",
        "100",
    )

    precip = next(
        v for v in json.loads(capsys.readouterr().out)["data_vars"] if v["name"] == "precip"
    )
    assert precip["n"] == 400
    assert len(precip["sample"]) == 101
    assert precip["sample"][-1] == "…"


def test_var_selects_variables(tmp_path, inspect_zarr, capsys):
    ds = make_gridded()
    ds["t2m"] = ds["precip"] + 1
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--format", "json", "--var", "t2m")

    out = json.loads(capsys.readouterr().out)
    assert [v["name"] for v in out["data_vars"]] == ["t2m"]
    assert out["omitted_data_vars"] == {"count": 1, "names": ["precip"]}


def test_unknown_var_names_the_variables(tmp_path, inspect_zarr, capsys):
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    with pytest.raises(SystemExit) as exc:
        run_skill(inspect_zarr, "-i", str(src), "--var", "tp")
    assert exc.value.code == 2
    assert "precip" in capsys.readouterr().err


def test_many_variables_and_long_attrs_are_capped(tmp_path, inspect_zarr, capsys):
    ds = make_gridded()
    for i in range(30):
        ds[f"v{i:02d}"] = ds["precip"]
    ds.attrs["notes"] = "x" * 5000
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values")

    out = capsys.readouterr().out
    assert out.count("sample:") == 20
    assert "… 11 more, not summarized (pass --var NAME): v19, v20" in out
    assert "x" * 5000 not in out
    assert "(5000 chars)" in out


def test_timedelta_coords_and_key_attrs_are_readable(tmp_path, inspect_zarr, capsys):
    ds = make_forecast(n_step=2)
    ds = ds.assign_coords(step=np.array([0, 3 * 3600], dtype="timedelta64[s]").astype("m8[ns]"))
    ds = xr.concat([ds, ds.assign_coords(step=ds.step + np.timedelta64(7, "D"))], dim="step")
    ds["tp"].attrs.update(cell_methods="step: mean", aggregation_period="7 day")
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src))

    out = capsys.readouterr().out
    assert "0 days, 0 days 03:00:00, 7 days, 7 days 03:00:00" in out
    assert "long_name: Total precipitation" in out
    assert "aggregation_period: 7 day" in out
    assert "cell_methods: step: mean" in out


def test_sample_keeps_leading_nan_and_datetime_stats(tmp_path, inspect_zarr, capsys):
    ds = make_gridded()
    ds["precip"].values[:, 0, :] = np.nan  # a clipped grid's empty first rows
    onset = np.full((3, 4), np.datetime64("NaT"), dtype="datetime64[ns]")
    onset[2, 3] = np.datetime64("2026-03-05")
    ds["onset"] = (("latitude", "longitude"), onset)
    src = write_zarr(ds, tmp_path / "in.zarr")
    run_skill(
        inspect_zarr, "-i", str(src), "--stats", "--values", "--format", "json", "--max-values", "4"
    )
    by_name = {v["name"]: v for v in json.loads(capsys.readouterr().out)["data_vars"]}
    assert by_name["precip"]["sample"] == [None, None, None, None, "…"]
    assert by_name["precip"]["n_nan"] == 8
    assert by_name["onset"]["n_finite"] == 1
    assert by_name["onset"]["min"] == "2026-03-05"
    assert by_name["onset"]["mean"] is None


def test_all_nan_variable_shows_nan(tmp_path, inspect_zarr, capsys):
    ds = make_gridded(n_time=1, lats=(1.0,), lons=(10.0, 11.0, 12.0), fill=np.nan)
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values")

    out = capsys.readouterr().out
    assert "finite 0/3" in out
    assert "sample: nan, nan, nan" in out


def test_skip_nan_samples_finite_values(tmp_path, inspect_zarr, capsys):
    ds = make_gridded()
    ds["precip"].values[:, 0, :] = np.nan  # a clipped grid's empty first rows
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(
        inspect_zarr, "-i", str(src), "--stats", "--values", "--max-values", "4", "--skip-nan"
    )

    out = capsys.readouterr().out
    assert "sample: 1, 1, 1, 1, …  (4 of 16 finite cells)" in out


def test_skip_nan_on_all_nan_variable(tmp_path, inspect_zarr, capsys):
    ds = make_gridded(n_time=1, lats=(1.0,), lons=(10.0, 11.0, 12.0), fill=np.nan)
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--stats", "--values", "--skip-nan")

    assert "sample: (no finite values)" in capsys.readouterr().out


def test_dataset_attrs_shown_without_history(tmp_path, inspect_zarr, capsys):
    ds = make_gridded()
    ds.attrs.update(climatology_start_time="1998-01-01", weather_skills_history="[]")
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src))
    out = capsys.readouterr().out
    assert "Attributes:" in out
    assert "climatology_start_time: 1998-01-01" in out
    assert "weather_skills_history" not in out

    run_skill(inspect_zarr, "-i", str(src), "--format", "json")
    attrs = json.loads(capsys.readouterr().out)["attrs"]
    assert attrs["climatology_start_time"] == "1998-01-01"
    assert "weather_skills_history" not in attrs


def _station_series():
    times = np.arange(np.datetime64("2026-01-01"), np.datetime64("2026-01-11"))
    data = np.arange(30, dtype="float64").reshape(3, 10)
    return xr.Dataset(
        {"precip": (("station_id", "time"), data, {"units": "mm d-1"})},
        coords={"station_id": ["TA00001", "TA00073", "TA00099"], "time": times},
    )


def test_isel_position_and_range(tmp_path, inspect_zarr, capsys):
    ds = make_gridded(n_time=5)
    ds["precip"][:] = np.arange(ds["precip"].size).reshape(ds["precip"].shape)
    src = write_zarr(ds, tmp_path / "in.zarr")

    run_skill(
        inspect_zarr,
        "-i",
        str(src),
        "--format",
        "json",
        "--values",
        "--isel",
        "time=-1",
        "--isel",
        "longitude=1:3",
    )

    out = json.loads(capsys.readouterr().out)
    assert out["dims"] == {"latitude": 3, "longitude": 2}
    time = next(c for c in out["coords"] if c["name"] == "time")
    assert time["dims"] == [] and time["values"] == ["2026-01-05"]
    precip = out["data_vars"][0]
    assert precip["sample"] == [49.0, 50.0, 53.0, 54.0, 57.0, 58.0]


def test_sel_label_and_inclusive_date_range(tmp_path, inspect_zarr, capsys):
    src = write_zarr(_station_series(), tmp_path / "in.zarr")

    run_skill(
        inspect_zarr,
        "-i",
        str(src),
        "--format",
        "json",
        "--values",
        "--sel",
        "station_id=TA00073",
        "--sel",
        "time=2026-01-03/2026-01-05",
    )

    out = json.loads(capsys.readouterr().out)
    assert out["dims"] == {"time": 3}
    assert out["data_vars"][0]["sample"] == [12.0, 13.0, 14.0]


def test_sel_numeric_picks_nearest(tmp_path, inspect_zarr, capsys):
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--format", "json", "--sel", "latitude=2.2")

    out = json.loads(capsys.readouterr().out)
    lat = next(c for c in out["coords"] if c["name"] == "latitude")
    assert lat["values"] == [2.0]
    assert "latitude" not in out["dims"]


@pytest.mark.parametrize(
    "args, message",
    [
        (["--isel", "member=0"], "DIM one of station_id, time"),
        (["--isel", "time"], "expected DIM=VALUE"),
        (["--isel", "time=10"], "time has 10 entries"),
        (["--isel", "time=x"], "positions must be integers"),
        (["--isel", "time=5:5"], "selects nothing"),
        (["--sel", "station_id=TA99999"], "station_id runs TA00001 to TA00099"),
        (["--sel", "time=2027-01-01/2027-02-01"], "selects nothing"),
    ],
)
def test_bad_selection_is_refused(tmp_path, inspect_zarr, capsys, args, message):
    src = write_zarr(_station_series(), tmp_path / "in.zarr")

    with pytest.raises(SystemExit) as exc:
        run_skill(inspect_zarr, "-i", str(src), *args)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_default_prints_structure_without_values(tmp_path, inspect_zarr, capsys):
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src))
    out = capsys.readouterr().out
    assert "precip (time, latitude, longitude) float64 2 × 3 × 4 [mm day-1]" in out
    assert "10, 11, 12, 13" in out
    assert "finite" not in out and "sample:" not in out

    run_skill(inspect_zarr, "-i", str(src), "--format", "json")
    precip = json.loads(capsys.readouterr().out)["data_vars"][0]
    assert precip["dtype"] == "float64"
    assert "sample" not in precip and "min" not in precip


@pytest.mark.parametrize(
    "args", [["--var", "precip"], ["--isel", "time=0"], ["--sel", "latitude=2"]]
)
def test_narrowing_alone_reads_no_values(tmp_path, inspect_zarr, capsys, args):
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), *args)

    out = capsys.readouterr().out
    assert "finite" not in out and "sample:" not in out


def test_stats_and_values_of_a_slice(tmp_path, inspect_zarr, capsys):
    src = write_zarr(_station_series(), tmp_path / "in.zarr")

    run_skill(inspect_zarr, "-i", str(src), "--sel", "station_id=TA00073", "--stats")
    out = capsys.readouterr().out
    assert "finite 10/10  min 10  max 19  mean 14.5" in out
    assert "sample:" not in out

    run_skill(inspect_zarr, "-i", str(src), "--isel", "station_id=1", "--values")
    out = capsys.readouterr().out
    assert "sample: 10, 11, 12, 13, 14, 15, 16, 17, 18, 19" in out
    assert "finite" not in out


def test_too_large_for_values_warns(tmp_path, capsys, monkeypatch):
    module = load_skill("inspect-zarr", "inspect_zarr")
    monkeypatch.setattr(module, "_MAX_STAT_CELLS", 12)
    src = write_zarr(make_gridded(), tmp_path / "in.zarr")

    run_skill(module.inspect_zarr, "-i", str(src), "--stats", "--values")
    captured = capsys.readouterr()
    assert "warning: precip has 24 cells, over the 12 limit" in captured.err
    assert "aggregate-temporal or summarize-dim" in captured.err
    assert "finite" not in captured.out and "sample:" not in captured.out

    run_skill(module.inspect_zarr, "-i", str(src), "--isel", "time=0", "--stats")
    captured = capsys.readouterr()
    assert "warning" not in captured.err
    assert "finite 12/12" in captured.out


def test_opens_zipped_zarr(tmp_path, inspect_zarr, capsys):
    import shutil

    src = write_zarr(make_gridded(), tmp_path / "in.zarr")
    zipped = shutil.make_archive(str(tmp_path / "in"), "zip", tmp_path, "in.zarr")

    run_skill(inspect_zarr, "-i", zipped)

    assert "precip (time, latitude, longitude)" in capsys.readouterr().out
    assert src.exists()


@pytest.mark.parametrize(
    "name, message", [("missing.zarr", "input not found"), ("x.nc", "not a Zarr store")]
)
def test_bad_input_is_refused(tmp_path, inspect_zarr, capsys, name, message):
    path = tmp_path / name
    if name.endswith(".nc"):
        path.write_bytes(b"CDF\x01")

    with pytest.raises(SystemExit) as exc:
        run_skill(inspect_zarr, "-i", str(path))
    assert exc.value.code == 2
    assert message in capsys.readouterr().err
