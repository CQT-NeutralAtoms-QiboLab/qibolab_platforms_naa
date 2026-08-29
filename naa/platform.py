"""Neutral-atom (NAA) qibolab platform.

Drives the AOD tweezer array on a Quantum Machines OPX1000 (LF-FEM). Each AOD is
driven by a multi-tone RF signal: every tone is a :class:`ToneChannel`
(single-input; its NCO frequency lives in the tone's ``ToneConfig`` and sets the
AOD deflection/position). Tones sharing an AOD share one physical output port but
have distinct frequencies; each tone is assigned its own QM real-time ``core``.
Digital TTL triggers are :class:`DigitalChannel`s; readback uses
:class:`AcquisitionChannel`s that probe a column tone.

Layer 2 (site -> qubit) is intentionally deferred: ``qubits={}``. There is no
qubit model yet — tones simply move atoms.
"""

import pathlib

from qibolab import ConfigKinds
from qibolab._core.components import AcquisitionChannel, DigitalChannel, ToneChannel
from qibolab._core.instruments.qm import QmController
from qibolab._core.instruments.qm.components import QmAcquisitionConfig
from qibolab._core.platform import Platform

FOLDER = pathlib.Path(__file__).parent

# --- Hardware addressing (OPX1000 convention: "{controller}/{fem}") -----------
CON = "con1"
LF_FEM1 = 1               # LF-FEM carrying col/row AOD tones, triggers, readout
LF_FEM2 = 2               # spare LF-FEM (declared; no channels routed to it yet)
DEVICE = f"{CON}/{LF_FEM1}"

COL_PORT = "3"            # analog output: column AOD (all column tones summed here)
ROW_PORT = "2"            # analog output: row AOD (all row tones summed here)
TRIG_PORTS = ["3", "4"]   # digital outputs: TTL triggers (separate bank from analog)
ACQUIRE_PORT = "2"        # analog input: readout

N_TWEEZERS = 3            # tones per axis -> N_TWEEZERS x N_TWEEZERS trap grid

# Register the QM-specific config kind used in parameters.json. ``ToneConfig`` and
# ``DigitalConfig`` are core built-ins (members of ``ChannelConfig``) and need no
# registration; only ``QmAcquisitionConfig`` (instrument-specific) does.
ConfigKinds.extend([QmAcquisitionConfig])


def create() -> Platform:
    """Build the NAA platform."""
    channels = {}

    # Column AOD tones — all share COL_PORT, each on its own real-time core.
    for i in range(N_TWEEZERS):
        channels[f"col_selector_{i + 1:02d}"] = ToneChannel(
            device=DEVICE, path=COL_PORT, core=f"col_AOD_{i + 1}"
        )
    # Row AOD tones — all share ROW_PORT.
    for i in range(N_TWEEZERS):
        channels[f"row_selector_{i + 1:02d}"] = ToneChannel(
            device=DEVICE, path=ROW_PORT, core=f"row_AOD_{i + 1}"
        )
    # TTL triggers — one dedicated digital port each.
    for i, port in enumerate(TRIG_PORTS):
        channels[f"trig_{i + 1:02d}"] = DigitalChannel(device=DEVICE, path=port)
    # Readout — acquisition channels probing a column tone.
    channels["detector"] = AcquisitionChannel(
        device=DEVICE, path=ACQUIRE_PORT, probe="col_selector_01"
    )
    channels["loopback"] = AcquisitionChannel(
        device=DEVICE, path=ACQUIRE_PORT, probe="col_selector_01"
    )

    instruments = {
        CON: QmController(
            address="192.168.88.247:80",
            fems={f"{CON}/{LF_FEM1}": "LF", f"{CON}/{LF_FEM2}": "LF"},
            channels=channels,
        )
    }

    # Layer 2 deferred: no qubit model yet.
    return Platform.load(path=FOLDER, instruments=instruments, qubits={})
