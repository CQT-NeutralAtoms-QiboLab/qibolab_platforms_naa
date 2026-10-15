"""Platform-level tests for the NAA platform (loads, coherent, executes).

Run:  QIBOLAB_PLATFORMS=<repo-root> pytest _tests/
"""
import os
import pathlib

import numpy as np
import pytest

from qibolab import Platform, create_platform
from qibolab._core.components import AcquisitionChannel, DigitalChannel, ToneChannel
from qibolab._core.execution_parameters import (
    AcquisitionType, AveragingMode, ExecutionParameters,
)
from qibolab._core.pulses import Gaussian, Pulse
from qibolab._core.sequence import PulseSequence
from qibolab._core.sweeper import Parameter, Sweeper

REPO = pathlib.Path(__file__).parents[1]
N_COLUMNS = 14
N_ROW_TONES = 14
COL_IDS = [f"col_selector_{i + 1:02d}" for i in range(N_COLUMNS)]
ROW_IDS = [f"row_selector_{i + 1:02d}" for i in range(N_ROW_TONES)]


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
    return next(i for i in platform.instruments.values() if hasattr(i, "channels"))


def _build_config(platform):
    """Populate the QUA Configuration from the platform (mirrors play(), no hardware)."""
    ctrl = _controller(platform)
    configs = platform.parameters.configs
    for ch_id in ctrl.channels:
        if ch_id in configs:
            ctrl.configure_channel(ch_id, configs)
    seq = PulseSequence(
        (cid, p) for cid, p in platform.parameters.pulses.items() if cid in ctrl.channels
    )
    ctrl.register_pulses(configs, seq)
    return ctrl.config.asdict()


# --- structure -------------------------------------------------------------

def test_platform_loads(platform):
    assert isinstance(platform, Platform) and platform.name == "naa"


def test_no_qubits_registered(platform):
    assert platform.qubits == {}


def test_tones_are_tonechannels_without_lo_or_mixer(platform):
    ch = _controller(platform).channels
    for cid in COL_IDS + ROW_IDS:
        assert isinstance(ch[cid], ToneChannel)
        assert not hasattr(ch[cid], "lo") and not hasattr(ch[cid], "mixer")


def test_triggers_are_digital(platform):
    ch = _controller(platform).channels
    for cid in ("trig_01", "trig_02"):
        assert isinstance(ch[cid], DigitalChannel)


def test_acquisition_channels_probe_a_tone(platform):
    ch = _controller(platform).channels
    for cid in ("detector", "loopback"):
        assert isinstance(ch[cid], AcquisitionChannel)
        assert ch[cid].probe == "col_selector_01"


def test_col_tones_all_on_same_port(platform):
    ch = _controller(platform).channels
    assert len({ch[c].port for c in COL_IDS}) == 1


def test_row_tones_all_on_same_port(platform):
    ch = _controller(platform).channels
    assert len({ch[c].port for c in ROW_IDS}) == 1


def test_col_row_on_different_ports(platform):
    ch = _controller(platform).channels
    assert ch[COL_IDS[0]].port != ch[ROW_IDS[0]].port


def test_btc_row_tones_share_column_cores_on_the_same_fem(platform):
    ch = _controller(platform).channels
    assert ch[ROW_IDS[0]].core == "row_AOD"
    for k in range(1, N_ROW_TONES):
        assert ch[ROW_IDS[k]].device == ch[COL_IDS[k]].device
        assert ch[ROW_IDS[k]].core == ch[COL_IDS[k]].core


def test_col_frequencies_distinct_and_positive(platform):
    got = [platform.parameters.configs[c].frequency for c in COL_IDS]
    assert len(got) == N_COLUMNS
    assert len(set(got)) == N_COLUMNS  # distinct tones
    assert all(f > 0 for f in got)


def test_row_frequency_positive(platform):
    got = [platform.parameters.configs[r].frequency for r in ROW_IDS]
    assert len(got) == N_ROW_TONES and all(f > 0 for f in got)


# --- config build ----------------------------------------------------------

def test_config_builds_coherently(platform):
    cfg = _build_config(platform)
    elements = cfg["elements"]
    # tones are singleInput elements with distinct, non-zero IFs
    for cid in COL_IDS + ROW_IDS:
        assert "singleInput" in elements[cid]
    col_ifs = [elements[c]["intermediate_frequency"] for c in COL_IDS]
    row_ifs = [elements[r]["intermediate_frequency"] for r in ROW_IDS]
    assert len(set(col_ifs)) == N_COLUMNS and all(f != 0 for f in col_ifs)
    assert len(set(row_ifs)) == 1 and all(f != 0 for f in row_ifs)
    # triggers are digital, acquisition present
    assert "digitalInputs" in elements["trig_01"]
    assert "outputs" in elements["detector"]


# --- end-to-end: chirp + frequency sweep -----------------------------------

def _assert_sweep_coupled(platform, channel_id, sweeper):
    """A frequency sweep must start at the swept tone's base frequency."""
    base = platform.parameters.configs[channel_id].frequency
    start = float(sweeper.values[0])
    assert base == start, (
        f"sweep on {channel_id} must start at its base frequency {base} Hz, "
        f"but sweeper starts at {start} Hz — set the base to match the sweep start."
    )


def test_chirp_sweep_end_to_end(platform):
    ctrl = _controller(platform)
    configs = platform.parameters.configs

    base = configs["col_selector_02"].frequency  # this tone's declared base frequency
    sweeper = Sweeper(
        parameter=Parameter.frequency,
        channels=["col_selector_02"],
        values=np.linspace(base, base + 10e6, 5),  # starts at the base -> coupled
    )
    _assert_sweep_coupled(platform, "col_selector_02", sweeper)

    seq = PulseSequence()
    seq.append(("col_selector_02", Pulse(
        duration=8000, amplitude=0.167,
        envelope=Gaussian(rel_sigma=0.5), chirp=(200e5, "Hz/nsec"),
    )))
    options = ExecutionParameters(
        nshots=100, relaxation_time=1000,
        acquisition_type=AcquisitionType.RAW, averaging_mode=AveragingMode.CYCLIC,
    )

    # not connected -> no-hardware path returns {"program", "config"}
    result = ctrl.play(configs, [seq], options, [[sweeper]])
    assert "program" in result and "config" in result
    assert result["config"]["elements"]["col_selector_02"]["intermediate_frequency"] == int(base)


def test_sweep_coupling_assertion_fires_when_uncoupled(platform):
    """The coupling guard must fail loudly if the sweep does not start at the base."""
    sweeper = Sweeper(
        parameter=Parameter.frequency,
        channels=["col_selector_02"],
        values=np.linspace(10e6, 20e6, 5),  # does not start at the tone's base -> mismatch
    )
    with pytest.raises(AssertionError):
        _assert_sweep_coupled(platform, "col_selector_02", sweeper)
