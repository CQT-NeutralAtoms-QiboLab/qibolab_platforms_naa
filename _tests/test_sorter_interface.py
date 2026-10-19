"""Common 07/08 interface and BTC planning regression tests."""

import pathlib
import sys

import numpy as np
import pytest

REPO = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(REPO / "operations"))

import platform_operations as ops  # noqa: E402


@pytest.mark.parametrize(
    "builder_name",
    ["07_atom_row_by_row_sorting.py", "08_atom_btc_sorting.py"],
)
def test_sorters_implement_the_same_platform_contract(monkeypatch, builder_name):
    monkeypatch.setattr(ops, "_BUILDER_FILE", ops._QM_SORTING / builder_name)
    _, sorter = ops._load_qm_sorting()
    assert callable(sorter.build_platform_program)
    assert callable(sorter.reconstruct_platform_result)


def test_default_builder_is_btc():
    assert ops._BUILDER_FILE.name == "08_atom_btc_sorting.py"


def test_btc_has_no_second_public_rearrangement_entrypoint():
    _, sorter = ops._load_qm_sorting()
    assert not hasattr(sorter, "rearrange_atoms_btc")


def test_btc_plan_and_common_reconstruction_contract():
    _, sorter = ops._load_qm_sorting()
    initial = np.array(
        [
            [1, 0, 0, 1],
            [1, 0, 0, 1],
            [0, 0, 0, 0],
            [0, 0, 0, 0],
        ],
        dtype=int,
    )
    target = np.zeros((4, 4), dtype=int)
    target[1:3, 1:3] = 1

    plan = sorter.plan_btc_python(initial, target, 2, 2)
    counts = [len(pairs) for _, _, pairs in plan["moves"]]
    data = [site for _, _, pairs in plan["moves"] for pair in pairs for site in pair]
    result = sorter.reconstruct_platform_result(
        data=data,
        count=counts,
        context={
            "atom_initial_occupation": initial,
            "band_columns": plan["band_columns"],
        },
    )

    assert plan["success"]
    assert np.array_equal(
        result["atom_intermediate_occupation"],
        plan["atom_intermediate_occupation"],
    )
    assert np.array_equal(result["atom_final_occupation"], target)


def test_btc_random_plans_succeed_exactly_when_supply_is_sufficient():
    _, sorter = ops._load_qm_sorting()
    target = np.zeros((20, 20), dtype=int)
    target[3:17, 3:17] = 1
    for seed in range(50):
        rng = np.random.default_rng(seed)
        initial = (rng.random((20, 20)) < 0.6).astype(int)
        plan = sorter.plan_btc_python(initial, target, 14, 14)
        assert plan["success"] == plan["sufficient_atoms"]
        assert np.max(plan["atom_final_occupation"]) <= 1


def test_07_common_reconstruction_contract(monkeypatch):
    monkeypatch.setattr(
        ops,
        "_BUILDER_FILE",
        ops._QM_SORTING / "07_atom_row_by_row_sorting.py",
    )
    _, sorter = ops._load_qm_sorting()
    result = sorter.reconstruct_platform_result(
        data=[0, 2, 1, 3],
        count=[1, 1],
        context={
            "atom_initial_occupation": [[1, 0, 0, 0], [0, 1, 0, 0]],
        },
    )
    assert result["atom_intermediate_occupation"] is None
    assert np.array_equal(
        result["atom_final_occupation"],
        [[0, 0, 1, 0], [0, 0, 0, 1]],
    )
