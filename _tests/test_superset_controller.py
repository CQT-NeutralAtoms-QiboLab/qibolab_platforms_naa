"""Offline regression tests for the controller's non-destructive superset behavior.

No hardware. Drives ``controller.play(...)`` with ``manager is None`` (which returns
``{"program", "config"}`` instead of executing) and checks that:

- the superset is set on the controller at platform build time;
- an ``execute()`` keeps the superset operations on every column and only *adds* the
  current sequence's op (never re-creates or strips elements);
- a second ``execute()`` starts from a fresh copy (superset intact, no op leaked from
  the previous run) -- i.e. no stripping and no accumulation;
- ``last_config`` is captured after a run;
- the ``_config_covers`` reuse gate behaves as intended.

These guard step 6 (the persistent-superset, non-destructive fill path).

Run:  QIBOLAB_PLATFORMS=<repo-root> pytest _tests/test_superset_controller.py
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
from qibolab._core.execution_parameters import (  # noqa: E402
    AcquisitionType, AveragingMode, ExecutionParameters,
)
from qibolab._core.pulses import Gaussian, Pulse  # noqa: E402
from qibolab._core.sequence import PulseSequence  # noqa: E402

import platform_operations as ops  # noqa: E402

RAMP_OPS = {"rampup", "rampdown", "const"}
N_COLUMNS = 14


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


def _controller(platform):
    return ops._get_qm_controller(platform)


def _options():
    return ExecutionParameters(
        nshots=100, relaxation_time=1000,
        acquisition_type=AcquisitionType.RAW, averaging_mode=AveragingMode.CYCLIC,
    )


def _drive(channel_id, rel_sigma=0.5, duration=8000):
    seq = PulseSequence()
    seq.append((channel_id, Pulse(
        duration=duration, amplitude=0.1, envelope=Gaussian(rel_sigma=rel_sigma),
    )))
    return seq


def _col_ops(config, name):
    return set(config["elements"][name]["operations"])


def test_superset_set_at_build(platform):
    assert _controller(platform).superset_config is not None


def test_execute_is_non_destructive(platform):
    """One execute() keeps the superset ops on all columns and adds its own op."""
    controller = _controller(platform)
    configs = platform.parameters.configs
    result = controller.play(configs, [_drive("col_selector_02")], _options(), [])
    config = result["config"]
    # every column still carries the superset ramp ops
    for i in range(N_COLUMNS):
        assert RAMP_OPS <= _col_ops(config, f"col_selector_{i + 1:02d}")
    # the driven column additionally carries the sequence's own op
    assert len(_col_ops(config, "col_selector_02")) > len(RAMP_OPS)
    assert controller.last_config is not None


def test_second_execute_is_a_fresh_copy(platform):
    """A later execute() must not inherit ops from an earlier one (fresh superset copy)."""
    controller = _controller(platform)
    configs = platform.parameters.configs
    controller.play(configs, [_drive("col_selector_02")], _options(), [])  # run #1 drives col_02
    result = controller.play(configs, [_drive("col_selector_05")], _options(), [])  # run #2 drives col_05
    config = result["config"]
    # col_02 was not driven in run #2 -> only the superset ops, nothing leaked from run #1
    assert _col_ops(config, "col_selector_02") == RAMP_OPS
    # col_05 (driven in run #2) has the superset ops plus its own
    assert RAMP_OPS <= _col_ops(config, "col_selector_05")
    assert len(_col_ops(config, "col_selector_05")) > len(RAMP_OPS)


def test_config_covers_reuse_gate(platform):
    controller = _controller(platform)
    superset = controller.superset_config
    configs = platform.parameters.configs
    exec_cfg = controller.play(configs, [_drive("col_selector_02")], _options(), [])["config"]

    assert controller._config_covers(superset, superset)          # equal -> reuse
    assert controller._config_covers(exec_cfg, superset)          # execute cfg covers a later raw run
    assert not controller._config_covers(superset, exec_cfg)      # superset lacks the execute's new op -> reopen
