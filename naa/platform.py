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

import importlib.util
import pathlib

from qibolab import ConfigKinds
from qibolab._core.components import AcquisitionChannel, DigitalChannel, ToneChannel
from qibolab._core.instruments.qm import QmController
from qibolab._core.instruments.qm.components import QmAcquisitionConfig
from qibolab._core.platform import Platform

FOLDER = pathlib.Path(__file__).parent


def _load_platform_operations():
    """Load ``operations/platform_operations.py`` by path (it is not a package)."""
    spec = importlib.util.spec_from_file_location(
        "naa_platform_operations", FOLDER.parent / "operations" / "platform_operations.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

# --- Hardware addressing (OPX1000 convention: "{controller}/{fem}") -----------
CON = "con1"
LF_FEM1 = 1               # LF-FEM carrying col/row AOD tones, triggers
LF_FEM2 = 2               # spare LF-FEM (declared; no channels routed to it yet)
DEVICE = f"{CON}/{LF_FEM1}"

COL_PORT = "3"            # analog output: column AOD (all column tones summed here)
ROW_PORT = "4"            # analog output: row AOD (all row tones summed here)
TRIG_PORTS = ["3", "4"]   # digital outputs: TTL triggers (separate bank from analog)
ACQUIRE_PORT = "2"        # analog input: readout

N_TWEEZERS = 8             # tones per axis -> 8 col + 8 row = 16 tones total

# Register the QM-specific config kind used in parameters.json. ``ToneConfig`` and
# ``DigitalConfig`` are core built-ins (members of ``ChannelConfig``) and need no
# registration; only ``QmAcquisitionConfig`` (instrument-specific) does.
ConfigKinds.extend([QmAcquisitionConfig])


def create() -> Platform:
    """Build the NAA platform."""
    channels = {}

    # Column AOD tones — all share COL_PORT, each on its own real-time core.
    for i in range(N_COLUMNS):
        channels[f"col_selector_{i + 1:02d}"] = ToneChannel(
            device=DEVICE, path=COL_PORT, core=f"col_AOD_{i + 1}"
        )
    # Row AOD — row_selector_01 is the scanned selector used by 07 and phase 1 of
    # BTC. The remaining logical tones are used only by BTC phase 2. They share the
    # column cores pairwise and are never played with their paired column element.
    channels["row_selector_01"] = ToneChannel(
        device=DEVICE, path=ROW_PORT, core="row_AOD"
    )
    for k in range(2, N_ROW_TONES + 1):
        channels[f"row_selector_{k:02d}"] = ToneChannel(
            device=DEVICE, path=ROW_PORT, core=f"col_AOD_{k}"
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
            address="192.168.88.244:80",
            fems={f"{CON}/{LF_FEM1}": "LF", f"{CON}/{LF_FEM2}": "LF"},
            channels=channels,
        )
    }

    # Layer 2 deferred: no qubit model yet.
    return Platform.load(path=FOLDER, instruments=instruments, qubits={})

if __name__ == "__main__":
    from qibolab._core.sequence import PulseSequence

    platform = create()
    platform.connect()

    # Sweep the col_selector_01 tone frequency across its 800 ns duration:
    # 50_000 Hz/nsec * 800 nsec = 40 MHz sweep (100 MHz -> 140 MHz).
    chirp_pulse = platform.parameters.pulses["col_selector_01"].model_copy(
        update={"chirp": (50_000, "Hz/nsec")}
    )

    sequence = PulseSequence()
    sequence.append(("col_selector_01", chirp_pulse))

    results = platform.execute([sequence], nshots=200, relaxation_time=500_000)
    platform.disconnect()
