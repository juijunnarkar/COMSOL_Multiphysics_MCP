"""Tests for results_sweep_to_csv and results_plane_integral (no COMSOL: a mock of MPh)."""

import csv

from src.tools.results import plane_integral, sweep_to_csv
from src.tools.study import create_study
from tests.mocks import FakeComponent, FakeModel


class SweepModel(FakeModel):
    """A FakeModel with mph.Model.parameter and .solve. The solve sets the evaluated value to 2 * parameter."""

    def __init__(self, fail_at=None):
        super().__init__([FakeComponent("comp1", {}, n_domains=1)])
        create_study(self)
        self.params = {}
        self.solved = []
        self.fail_at = fail_at

    def parameter(self, name, value=None):
        self.params[name] = value

    def solve(self, study):
        self.solved.append(study)
        v = float(self.params["Q"].split("[")[0])
        if v == self.fail_at:
            raise RuntimeError("Exception:\n\tFailed to find a solution.")
        self.java.result().value = 2 * v


DP = {"name": "dp", "expression": "p", "entities": [1], "minus_entities": [2], "unit": "Pa"}
PMAX = {"name": "p_max", "operation": "max", "expression": "p", "entity_type": "domain", "entities": [1]}


def read_rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def test_sweep_sets_each_value_solves_by_label_and_writes_one_row_each(tmp_path):
    model = SweepModel()
    out = tmp_path / "sweep.csv"
    result = sweep_to_csv(model, "std1", "Q", [0.25, 0.5], [PMAX, DP], str(out), unit="L/min")
    assert result["success"] is True, result
    assert model.solved == ["Study 1", "Study 1"]  # the tag maps to the label that MPh solves by
    assert model.params["Q"] == "0.5[L/min]"
    rows = read_rows(out)
    assert [r["Q"] for r in rows] == ["0.25", "0.5"]
    assert [float(r["p_max"]) for r in rows] == [0.5, 1.0]
    assert [float(r["dp"]) for r in rows] == [0.0, 0.0]  # the mock gives the same value on both faces
    assert all(r["status"] == "ok" for r in rows)


def test_sweep_difference_uses_two_nodes_and_removes_them(tmp_path):
    model = SweepModel()
    sweep_to_csv(model, "std1", "Q", [1], [DP], str(tmp_path / "s.csv"))
    created = model.java.result().created
    assert [n.type for n in created] == ["AvSurface", "AvSurface"]
    assert [n.values["unit"] for n in created] == [["Pa"], ["Pa"]]
    assert model.java.result().numerical().tags() == []


def test_sweep_keeps_going_after_a_failed_solve_and_reports_it(tmp_path):
    model = SweepModel(fail_at=0.5)
    out = tmp_path / "s.csv"
    result = sweep_to_csv(model, "std1", "Q", [0.25, 0.5, 0.75], [PMAX], str(out))
    assert result["success"] is False
    assert result["failed_values"] == [0.5]
    rows = read_rows(out)
    assert [r["status"] for r in rows] == ["ok", "failed", "ok"]
    assert rows[1]["error"] == "Exception:"
    assert rows[1]["p_max"] == ""


def test_sweep_stop_on_error_keeps_the_rows_done(tmp_path):
    model = SweepModel(fail_at=0.5)
    out = tmp_path / "s.csv"
    result = sweep_to_csv(model, "std1", "Q", [0.25, 0.5, 0.75], [PMAX], str(out), stop_on_error=True)
    assert result["not_run"] == [0.75]
    assert [r["status"] for r in read_rows(out)] == ["ok", "failed"]


def test_sweep_rejects_outputs_without_a_unique_name(tmp_path):
    model = SweepModel()
    bad = [dict(PMAX), dict(PMAX)]
    assert sweep_to_csv(model, "std1", "Q", [1], bad, str(tmp_path / "s.csv"))["success"] is False
    assert sweep_to_csv(model, "std1", "Q", [1], [{"name": "a"}], str(tmp_path / "s.csv"))["success"] is False
    assert model.solved == []


def test_plane_integral_makes_a_cut_plane_and_removes_it():
    model = SweepModel()
    result = plane_integral(model, "x", "50[mm]", ["u*(y<1[mm])", "(y<1[mm])"], dataset="dset2")
    assert result["success"] is True, result
    assert result["values"] == [42.0, 42.0]
    res = model.java.result()
    cut = res.datasets["cpl_int1"]
    assert cut.type == "CutPlane"
    assert cut.values == {"data": "dset2", "quickplane": "yz", "quickx": "50[mm]"}
    node = res.created[0]
    assert node.type == "IntSurface" and node.values["data"] == "cpl_int1"
    assert res.dataset().tags() == [] and res.numerical().tags() == []


def test_plane_integral_maps_each_axis_and_rejects_others():
    model = SweepModel()
    plane_integral(model, "z", "1[mm]", "w")
    assert model.java.result().datasets["cpl_int1"].values["quickplane"] == "xy"
    assert plane_integral(model, "r", "1", "u")["success"] is False


def test_plane_integral_rejects_a_2d_model():
    model = FakeModel([FakeComponent("comp1", {}, n_domains=1, sdim=2)])
    assert plane_integral(model, "x", "0", "u")["success"] is False
