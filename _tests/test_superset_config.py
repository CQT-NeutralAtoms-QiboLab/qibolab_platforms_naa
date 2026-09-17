"""Offline verification of the superset config (ingredient 2, step 5).

No hardware. Builds the platform-owned ``superset_config`` (platform layout merged
with the sorting engine's operations/pulses/waveforms) and the sorting program on
the platform element names, and checks:

- 14 column elements + 1 row element carry rampup/const/rampdown, detector carries
  readout, and the backing pulses/waveforms/integration_weights are present;
- every operation resolves to an existing pulse;
- the distinct QM core count is within the LF-FEM budget (<= 16);
- ``build_platform_config`` does not pollute the controller's live config;
- the program (built on the platform element names) assembles via
  ``generate_qua_script`` and references only elements the superset declares.

This is a grammar/structure check, not a waveform check; a real compile needs the QOP.

Run:  QIBOLAB_PLATFORMS=<repo-root> pytest _tests/test_superset_config.py
"""
import os
import pathlib
import sys

import matplotlib
import pytest

matplotlib.use("Agg")  # the sorting pack imports matplotlib; keep it headless

REPO = pathlib.Path(__file__).parents[1]
sys.path.insert(0, str(REPO / "operations"))

from qibolab import create_platform  # noqa: E402
from qm import generate_qua_script  # noqa: E402

import platform_operations as ops  # noqa: E402

CORE_BUDGET = 16
N_COLUMNS = 14
RAMP_OPS = {"rampup", "rampdown", "const"}


@pytest.fixture(scope="module")
def platform():
    prev = os.environ.get("QIBOLAB_PLATFORMS")
    os.environ["QIBOLAB_PLATFORMS"] = str(REPO)
    try:
        yield create_platform("naa")
    finally:
        if prev is None:
            os.environ.pop("QIBOLAB_PLATFORMS", None)
        else:
            os.environ["QIBOLAB_PLATFORMS"] = prev


@pytest.fixture(scope="module")
def superset(platform):
    platform_config = ops.build_platform_config(platform)
    cfg, _ = ops._load_qm_sorting()
    return ops.merge_qm_sorting_config(platform_config, cfg.config)


# --- structure -------------------------------------------------------------

def test_columns_have_ramp_ops(superset):
    cols = [n for n in superset["elements"] if n.startswith("col_selector_")]
    assert len(cols) == N_COLUMNS
    for name in cols:
        assert RAMP_OPS <= set(superset["elements"][name]["operations"])


def test_row_has_ramp_ops(superset):
    rows = [n for n in superset["elements"] if n.startswith("row_selector_")]
    assert rows == ["row_selector_01"]
    assert RAMP_OPS <= set(superset["elements"]["row_selector_01"]["operations"])


def test_detector_has_readout(superset):
    assert "readout" in superset["elements"]["detector"]["operations"]


def test_backing_sections_present(superset):
    assert superset.get("pulses") and superset.get("waveforms")
    assert superset.get("integration_weights")


def test_every_operation_resolves_to_a_pulse(superset):
    pulses = superset.get("pulses", {})
    missing = [
        (name, op, pulse)
        for name, elem in superset["elements"].items()
        for op, pulse in elem.get("operations", {}).items()
        if pulse not in pulses
    ]
    assert missing == []


def test_core_budget(superset):
    cores = {e.get("core") for e in superset["elements"].values() if e.get("core")}
    assert len(cores) <= CORE_BUDGET


# --- no pollution ----------------------------------------------------------

def test_build_platform_config_does_not_pollute(platform):
    controller = ops._get_qm_controller(platform)
    before = controller.config.asdict()
    ops.build_platform_config(platform)
    assert controller.config.asdict() == before


# --- program assembles against the superset --------------------------------

def test_program_assembles_against_superset(platform, superset):
    controller = ops._get_qm_controller(platform)
    cols, row, det = ops._platform_element_names(controller)
    cfg, builder = ops._load_qm_sorting()
    program, _ = ops.build_qm_sorting_program(
        cfg, builder,
        col_element_names=cols, row_element_name=row, detector_element_name=det,
        seed=0,
    )
    # every element the program plays on is declared in the superset
    names = set(cols) | {row, det}
    assert names <= set(superset["elements"])
    # assembles (grammar) against the superset
    text = generate_qua_script(program, superset)
    assert text.count("play(") > 0
