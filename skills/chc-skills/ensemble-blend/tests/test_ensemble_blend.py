"""Tests for ensemble-blend on synthetic ensembles (no network)."""

from __future__ import annotations

import json

import numpy as np
import pytest
import xarray as xr
from conftest import load_skill, make_forecast, run_skill, write_zarr

# Model A: 4 members (0, 10, 20, 30 mm); model B: 2 members (40, 60 mm), on every cell.
A_VALUES = (0.0, 10.0, 20.0, 30.0)
B_VALUES = (40.0, 60.0)


@pytest.fixture(scope="module")
def mod():
    return load_skill("ensemble-blend", "ensemble_blend")


def _model(path, values, n_step=2, units="mm", lons=(10.0, 11.0), nan_members=0):
    ds = make_forecast(n_step=n_step, lons=lons, members=len(values) + nan_members)
    data = np.full(ds["tp"].shape, np.nan)
    data[: len(values)] = np.asarray(values)[:, None, None, None]
    ds["tp"].values = data
    ds["tp"].attrs["units"] = units
    return write_zarr(ds, path)


def _run(mod, tmp_path, *args, inputs=None):
    if inputs is None:
        inputs = [
            _model(tmp_path / "a_weekly.zarr", A_VALUES),
            _model(tmp_path / "b_weekly.zarr", B_VALUES),
        ]
    out = tmp_path / "blend.zarr"
    argv = [a for p in inputs for a in ("-i", str(p))]
    run_skill(mod.ensemble_blend, *argv, *args, "-o", str(out))
    return xr.open_zarr(out, consolidated=True).load()


def _weighted_stats(tp, weight):
    mean = float(tp.weighted(weight).mean("number").isel(step=0, latitude=0, longitude=0))
    prob = float((tp > 25).weighted(weight).mean("number").isel(step=0, latitude=0, longitude=0))
    return mean, prob


def test_weighted_keeps_every_member_with_its_weight(mod, tmp_path):
    out = _run(mod, tmp_path, "--weight", "a=0.6", "--weight", "b=0.4", "--method", "weighted")
    assert out.sizes["number"] == 6
    w = out["member_weight"]
    np.testing.assert_allclose(w.isel(step=0).values, [0.15] * 4 + [0.2] * 2)
    np.testing.assert_allclose(w.sum("number").values, 1.0)
    assert list(out["source_model"].values) == ["a"] * 4 + ["b"] * 2
    mean, prob = _weighted_stats(out["tp"], w)
    assert mean == pytest.approx(29.0)
    assert prob == pytest.approx(0.55)
    assert json.loads(out.attrs["ensemble_blend_weights"])["lead1"] == {"a": 0.6, "b": 0.4}


def test_copies_repeat_members_by_weight(mod, tmp_path):
    out = _run(mod, tmp_path, "--weight", "a=0.6", "--weight", "b=0.4", "--members", "20")
    tp = out["tp"].isel(step=0, latitude=0, longitude=0)
    assert out.sizes["number"] == 20
    # 12 slots for A (3 per member), 8 for B (4 per member): exact.
    assert sorted(tp.values.tolist()) == sorted([*A_VALUES * 3, *B_VALUES * 4])
    assert float(tp.mean()) == pytest.approx(29.0)
    assert float((tp > 25).mean()) == pytest.approx(0.55)
    assert set(out["source_model"].dims) == {"step", "number"}


def test_copies_default_size_is_exact_when_possible(mod, tmp_path):
    out = _run(mod, tmp_path, "--weight", "a=0.6", "--weight", "b=0.4")
    # Every member needs 7 slots; 20 is the first size where the copies divide evenly.
    assert out.sizes["number"] == 20
    assert out.attrs["ensemble_blend_max_probability_error"] == 0


def test_copies_small_size_keeps_every_member(mod, tmp_path, capsys):
    out = _run(mod, tmp_path, "--weight", "a=0.6", "--weight", "b=0.4", "--members", "7")
    values = set(out["tp"].isel(step=0, latitude=0, longitude=0).values.tolist())
    assert values == set(A_VALUES) | set(B_VALUES)
    assert out.attrs["ensemble_blend_max_probability_error"] > 0.01
    assert "within" in capsys.readouterr().err


def test_copies_dropping_members_is_noted(mod, tmp_path, capsys):
    out = _run(mod, tmp_path, "--weight", "a=0.6", "--weight", "b=0.4", "--members", "5")
    assert out.sizes["number"] == 5
    assert "ensemble_blend_max_probability_error" not in out.attrs
    assert "some members are left out" in capsys.readouterr().err


def test_copies_same_weights_keep_one_member_across_leads(mod, tmp_path):
    out = _run(mod, tmp_path, "--weight", "a=0.7", "--weight", "b=0.3", "--members", "9")
    for coord in ("source_model", "source_member"):
        values = out[coord].transpose("step", "number").values
        np.testing.assert_array_equal(values[0], values[1])


def test_copies_same_seed_same_members(mod, tmp_path):
    first = _run(mod, tmp_path, "--members", "9")["source_member"].values
    again = _run(mod, tmp_path, "--members", "9")["source_member"].values
    np.testing.assert_array_equal(first, again)


def test_equal_weights_by_default(mod, tmp_path):
    out = _run(mod, tmp_path, "--method", "weighted")
    np.testing.assert_allclose(out["member_weight"].isel(step=0).values, [0.125] * 4 + [0.25] * 2)


def test_per_lead_weights_and_model_missing_a_lead(mod, tmp_path, capsys):
    inputs = [
        _model(tmp_path / "a.zarr", A_VALUES, n_step=2),
        _model(tmp_path / "b.zarr", B_VALUES, n_step=1),
    ]
    weights = tmp_path / "w.json"
    weights.write_text(json.dumps({"week1": {"a": 0.6, "b": 0.4}, "week2": {"a": 0.5, "b": 0.5}}))
    out = _run(mod, tmp_path, "--weights", str(weights), "--method", "weighted", inputs=inputs)
    w = out["member_weight"]
    np.testing.assert_allclose(w.isel(step=0).values, [0.15] * 4 + [0.2] * 2)
    # B has no second lead: A takes all the weight there.
    np.testing.assert_allclose(w.isel(step=1).values, [0.25] * 4 + [0.0] * 2)
    assert "no data at lead2" in capsys.readouterr().err


def test_nan_padded_members_are_dropped(mod, tmp_path):
    inputs = [
        _model(tmp_path / "a.zarr", A_VALUES),
        _model(tmp_path / "b.zarr", B_VALUES, nan_members=3),
    ]
    out = _run(mod, tmp_path, "--method", "weighted", inputs=inputs)
    assert out.sizes["number"] == 6
    assert out.attrs["ensemble_blend_members"] == json.dumps({"a": 4, "b": 2})


def test_units_converted_to_first_input(mod, tmp_path):
    inputs = [
        _model(tmp_path / "a.zarr", A_VALUES),
        _model(tmp_path / "b.zarr", (4.0, 6.0), units="cm"),
    ]
    out = _run(mod, tmp_path, "--method", "weighted", inputs=inputs)
    assert out["tp"].attrs["units"] == "mm"
    np.testing.assert_allclose(
        out["tp"].isel(step=0, latitude=0, longitude=0).values[4:], B_VALUES, rtol=1e-6
    )


def test_labels_from_flag(mod, tmp_path):
    out = _run(
        mod, tmp_path, "--label", "ecmwf", "--label", "gefs", "--weights", '{"ecmwf": 1, "gefs": 3}'
    )
    assert set(out["source_model"].values.ravel()) == {"ecmwf", "gefs"}
    assert json.loads(out.attrs["ensemble_blend_weights"])["lead1"] == {"ecmwf": 0.25, "gefs": 0.75}


@pytest.mark.parametrize(
    "args",
    [
        ("--weight", "a=0.5", "--weight", "c=0.5"),  # unknown model
        ("--weights", '{"lead1": {"a": 1}}'),  # lead2 has no weights
        ("--weight", "a=-1", "--weight", "b=2"),  # negative weight
        ("--weights", '{"a": 1}', "--weight", "b=1"),  # both forms
        ("--method", "weighted", "--members", "10"),
    ],
)
def test_bad_weights_exit_2(mod, tmp_path, args):
    with pytest.raises(SystemExit) as exc:
        _run(mod, tmp_path, *args)
    assert exc.value.code == 2


def test_different_grids_exit_2(mod, tmp_path, capsys):
    inputs = [
        _model(tmp_path / "a.zarr", A_VALUES),
        _model(tmp_path / "b.zarr", B_VALUES, lons=(20.0, 21.0)),
    ]
    with pytest.raises(SystemExit) as exc:
        _run(mod, tmp_path, inputs=inputs)
    assert exc.value.code == 2
    assert "one grid" in capsys.readouterr().err
