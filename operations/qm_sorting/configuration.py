# %%

import math
from pathlib import Path
from pprint import pprint

import numpy as np
import plotly.io as pio
from qm import *
from qm.qua import *
from qualang_tools.config.waveform_tools import drag_gaussian_pulse_waveforms
from qualang_tools.units import unit

pio.renderers.default = "browser"
u = unit(coerce_to_integer=True)


# Slot numbers for FEMs.
# NOTE: these LF_* layout values are DEFAULTS for standalone pack runs. When the pack
# is driven through the qibolab platform, ``sync_cfg_from_platform`` (in
# operations/platform_operations.py) overwrites them from the platform's declared
# channels and then calls ``build_config()`` to regenerate ``config``. The platform
# is the single source of truth for the hardware layout.
LF_ROW = {4: 1}         # means: “for FEM slot 4, the row output is on port 1.”
LF_COL = {4: 2}         # means: “for FEM slot 4, the column output is on port 2.”
LF_TRIG = {4: [1, 8]}   # means: “for FEM slot 4, the trigger outputs are on ports 1 and 8.”

# Readout
LF_RO = (4, 2)
# Loopback connections for testing. Format: [(output_slot, output_port), (input_slot, input_port)]
LF_LOOPBACK = [(4, 2), LF_RO]

# # Slot numbers for FEMs
# LF_ROW = {1: 8}
# LF_COL = {1: 4}
# LF_TRIG = {1: [1, 8]}

# # Readout
# LF_RO = (1, 1)
# # Loopback connections for testing. Format: [(output_slot, output_port), (input_slot, input_port)]
# _LF_COL = list(LF_COL.items())[0]
# LF_LOOPBACK = [(_LF_COL[0], _LF_COL[1]), LF_RO]
# # LF_LOOPBACK = [(1, 1), LF_RO]


nb_of_rows = 20
nb_of_cols = nb_of_rows
total_sites = nb_of_rows * nb_of_cols
nb_of_segments = 1000

######################
# Network parameters #
######################

# qop_ip = "192.168.88.254"
# cluster_name = "YaqumoQM"
qop_ip = "172.16.33.114"
cluster_name = "CS_4"
# qop_ip = "192.168.88.252"
# cluster_name = "Cluster_1"
qop_port = None

# Path to save data
save_dir = Path(__file__).parent.resolve() / "Data"
save_dir.mkdir(exist_ok=True)

default_additional_files = {
    "configuration.py": "configuration.py",
}

##########################
# Dynamic array geometry #
##########################
assert len(LF_ROW) == 1
# Maximum set by number of cores in each LF-FEM (16), 14 if using readout.
MAX_NUMBER_OF_TWEEZERS_PER_FEM = int(min(nb_of_cols / len(LF_COL), 14))
total_number_of_tweezers = MAX_NUMBER_OF_TWEEZERS_PER_FEM * len(LF_COL)
combiner_rescaling = np.ones(len(LF_COL))
# Row/Column frequencies and frequency spacing for setting tweezer separation.
# column_min_IF = 100e6
# column_spacing = 10e6
# column_IFs = np.array([column_min_IF + i * column_spacing for i in range(total_number_of_tweezers)])
column_IFs = np.linspace(60e6, 130e6, nb_of_cols)
column_spacing = column_IFs[1] - column_IFs[0]
row_min_IF = 100e6
row_spacing = 20e6
row_IFs = np.array([row_min_IF + i * row_spacing for i in range(nb_of_rows)])
# phases_list is (re)built inside build_config() from total_number_of_tweezers.
# phases_list = np.zeros(total_number_of_tweezers)
# duration of AOD constant pulse
aod_const_len = 1 * u.ms
rampup_length = 1 * u.us
rampdown_length = rampup_length
ramp_sampling_rate = 1e9

assert aod_const_len % nb_of_segments == 0, f"{aod_const_len=} must be divisible by {nb_of_segments=}"
overhead_per_segment = 60 * u.ns
segment_length = aod_const_len // nb_of_segments  # segment length in ns
compensated_segment_length = segment_length - overhead_per_segment
assert compensated_segment_length > 0, f"{compensated_segment_length=} must be positive"

# WARNING: total output cannot exceed 0.5V,
# must be < 0.49/MAX_NUMBER_OF_TWEEZERS_PER_FEM
chirp_pulse_amplitude = 0.4
# chirp_pulse_amplitude = 0.5 / MAX_NUMBER_OF_TWEEZERS_PER_FEM

# readout length
readout_len = aod_const_len + (rampup_length + rampdown_length) * 2

# trigger length
trig_length = 1 * u.us

threshold = -0.2290

shareable = False

#################
# Helpers       #
#################

# Port template reused for every LF analog output.
_port_cfg = {
    "offset": 0.0,
    "sampling_rate": 1e9,
    "output_mode": "direct",
    "upsampling_mode": "mw",
    "shareable": shareable,
}


def _lf_analog_outputs(ports):
    if isinstance(ports, int):
        ports = [ports]
    return {p: dict(_port_cfg) for p in ports}


def _merge_fem(*args):
    merged = {"type": "LF", "analog_outputs": {}, "analog_inputs": {}, "digital_outputs": {}}
    for fem in args:
        if not fem:
            continue
        for key in ["analog_outputs", "analog_inputs", "digital_outputs"]:
            merged[key] |= fem.get(key, {})
    return merged


def _aod_elem(slot, port, ops, IF=200.0 * u.MHz, core=None):
    elem = {
        "singleInput": {"port": ("con1", slot, port)},
        "intermediate_frequency": IF,
        "operations": ops | {"const": "const_pulse"},
    }
    if core:
        elem["core"] = core
    return elem


# Waveforms
def blackman(t, v_start, v_end):
    """
    Amplitude waveform that minimizes the amount of side lobes in the Fourier domain.
    :param t: pulse duration [ns] (int)
    :param v_start: start amplitude [V] (float)
    :param v_end: end amplitude [V] (float)
    :return:
    """
    time_vector = np.asarray([x * 1.0 for x in range(int(t))])
    black = v_start + (
        time_vector / t
        - (25 / (42 * np.pi)) * np.sin(2 * np.pi * time_vector / t)
        + (1 / (21 * np.pi)) * np.sin(4 * np.pi * time_vector / t)
    ) * (v_end - v_start)
    return black


#############################
# Per-tone column interface #
#############################
# ``column_tones`` is the single list that drives how the column AODs are built: one
# entry per tweezer tone, ``(slot, port, core, IF)``. ``build_config`` iterates this
# list (instead of a nested ``LF_COL x MAX`` loop), so the columns can live on one FEM
# or be spread over several, evenly or not, purely by what the list says. The default
# below reproduces the historical nested-loop layout exactly; ``sync_cfg_from_platform``
# replaces it with the platform's declared placement.
def _default_column_tones():
    tones = []
    for i, (slot, port) in enumerate(LF_COL.items()):
        for j in range(MAX_NUMBER_OF_TWEEZERS_PER_FEM):
            tweezer_index = i * MAX_NUMBER_OF_TWEEZERS_PER_FEM + j
            tones.append((slot, port, f"col_AOD_{tweezer_index + 1}", column_IFs[tweezer_index]))
    return tones


column_tones = _default_column_tones()


#################
# Configuration #
#################
def build_config():
    """Build ``config`` from the CURRENT module globals.

    Re-runnable builder for the pack's QUA config. Called once at import to produce
    the default (standalone) config, and again by ``sync_cfg_from_platform`` after it
    has overwritten the layout globals, so ``config`` always matches the current
    globals. The column AODs are generated by iterating ``column_tones`` (one entry
    per tweezer), which is what lets any FEM/port split flow through from the platform.

    Platform-driven here (set by ``sync_cfg_from_platform`` from the platform's
    channels, NOT by this file): hardware **placement + counts** — ``column_tones``,
    ``total_number_of_tweezers``, and the ``LF_ROW``/``LF_COL``/``LF_TRIG``/``LF_RO``/
    ``LF_LOOPBACK`` layout.

    Still "Experiment Specs" — owned by THIS file, NOT the platform (to be revisited
    in a later pass that decides where they belong):
    - Lattice geometry: ``nb_of_rows``, ``nb_of_cols``, ``total_sites``.
    - Column frequency grid: ``column_IFs``, ``column_spacing``.
    - Row frequency schedule: ``row_min_IF``, ``row_spacing``, ``row_IFs``.
    - Tweezer phases: ``phases_list`` (its length follows the platform's tweezer
      count, but the phase VALUES are chosen here).
    - Sorting / pulse timing & shape: ``aod_const_len``, ``rampup_length``,
      ``rampdown_length``, ``ramp_sampling_rate``, ``nb_of_segments``,
      ``overhead_per_segment``, ``chirp_pulse_amplitude``, ``trig_length``.
    - Readout: ``threshold``, ``readout_len``.
    - Standalone-run only (not platform layout): ``qop_ip``, ``cluster_name``,
      ``save_dir``.
    """
    global config, phases_list, total_number_of_tweezers, combiner_rescaling

    # Counts + per-tweezer arrays follow the (possibly platform-synced) tone list.
    total_number_of_tweezers = len(column_tones)
    combiner_rescaling = np.ones(len(LF_COL))
    phases_list = np.random.uniform(0, 1, size=total_number_of_tweezers)

    ############################
    # Define controller config
    row_fem = {
        slot: {
            "type": "LF",
            "analog_outputs": _lf_analog_outputs(ports),
        }
        for slot, ports in LF_ROW.items()
    }
    # Column FEMs/ports are derived from the tone list (group ports by slot), so an
    # uneven or multi-FEM column split is represented faithfully.
    col_ports_by_slot = {}
    for slot, port, _core, _IF in column_tones:
        col_ports_by_slot.setdefault(slot, set()).add(port)
    col_fem = {
        slot: {
            "type": "LF",
            "analog_outputs": _lf_analog_outputs(sorted(ports)),
        }
        for slot, ports in col_ports_by_slot.items()
    }
    trig_fem = {
        slot: {
            "type": "LF",
            "digital_outputs": {
                p: {
                    "shareable": shareable,
                }
                for p in ports
            },
        }
        for slot, ports in LF_TRIG.items()
    }
    readout_fem = {}
    for slot, port in [LF_RO, LF_LOOPBACK[1]]:
        readout_fem.setdefault(slot, {"type": "LF", "analog_inputs": {}})
        readout_fem[slot]["analog_inputs"][port] = {
            "offset": 0.0,
            "sampling_rate": 1e9,
            "shareable": shareable,
        }
    slot, port = LF_LOOPBACK[0]
    readout_fem[slot]["analog_outputs"] = _lf_analog_outputs(port)

    fems = {}
    for slot in row_fem.keys() | col_fem.keys() | trig_fem.keys() | readout_fem.keys():
        r, c, t, ro = row_fem.get(slot), col_fem.get(slot), trig_fem.get(slot), readout_fem.get(slot)
        fems[slot] = _merge_fem(r, c, t, ro)

    controller_config = {
        "controllers": {
            "con1": {
                "type": "opx1000",
                "fems": fems,
            }
        }
    }

    #########################
    # Define logical config

    # Elements
    row_elems = {}
    for slot, port in LF_ROW.items():
        core = "row_AOD"
        row_elems |= {
            core: _aod_elem(
                slot,
                port,
                {
                    "rampup": "row_rampup_pulse",
                    "rampdown": "row_rampdown_pulse",
                },
                core=core,
            ),
        }

    # Column elements are built directly from the tone list: one element per tweezer.
    col_elems = {}
    for slot, port, core, IF in column_tones:
        col_elems |= {
            core: _aod_elem(
                slot,
                port,
                {
                    "rampup": "col_rampup_pulse",
                    "rampdown": "col_rampdown_pulse",
                },
                IF=IF,
                core=core,
            ),
        }

    trig_elems = {}
    for slot, ports in LF_TRIG.items():
        for i, port in enumerate(ports):
            trig_elems |= {
                f"trig_{i + 1}": {
                    "digitalInputs": {
                        "trig": {
                            "port": ("con1", slot, port),
                            "delay": 0,
                            "buffer": 0,
                        }
                    },
                    "operations": {"trig": "trig_pulse"},
                }
            }

    readout_elem = {
        "detector": {
            "singleInput": {"port": ("con1", LF_LOOPBACK[0][0], LF_LOOPBACK[0][1])},
            # same as loopback since it is already defined as an analog input in the readout_fem
            "intermediate_frequency": 0,
            "operations": {"readout": "readout_zero_pulse"},
            "outputs": {"out1": ("con1", LF_RO[0], LF_RO[1])},
            "time_of_flight": 28,
            "smearing": 0,
        },
        "loopback": {
            "singleInput": {"port": ("con1", LF_LOOPBACK[0][0], LF_LOOPBACK[0][1])},
            "intermediate_frequency": 0,
            "operations": {"readout": "readout_zero_pulse"},
            "outputs": {"out1": ("con1", LF_LOOPBACK[1][0], LF_LOOPBACK[1][1])},
            "time_of_flight": 28,
            "smearing": 0,
        },
    }

    logical_config = {
        "elements": {
            **row_elems,
            **col_elems,
            **trig_elems,
            **readout_elem,
        },
        "pulses": {
            "const_pulse": {"operation": "control", "length": aod_const_len, "waveforms": {"single": "const_wf"}},
            # large-scale atom transport arbitrary waveform pulses
            "row_rampup_pulse": {
                "operation": "control",
                "length": rampup_length,
                "waveforms": {"single": "row_rampup_wf"},
            },
            "row_rampdown_pulse": {
                "operation": "control",
                "length": rampdown_length,
                "waveforms": {"single": "row_rampdown_wf"},
            },
            "col_rampup_pulse": {
                "operation": "control",
                "length": rampup_length,
                "waveforms": {"single": "col_rampup_wf"},
            },
            "col_rampdown_pulse": {
                "operation": "control",
                "length": rampdown_length,
                "waveforms": {"single": "col_rampdown_wf"},
            },
            "trig_pulse": {"operation": "control", "length": trig_length, "digital_marker": "ON"},
            "readout_zero_pulse": {
                "operation": "measurement",
                "length": readout_len,
                "waveforms": {"single": "zero_wf"},
                "digital_marker": "ON",
                "integration_weights": {
                    "constant": "constant_weights",
                },
            },
        },
        "waveforms": {
            "zero_wf": {"type": "constant", "sample": 0.0},
            "const_wf": {"type": "constant", "sample": chirp_pulse_amplitude},
            "row_rampup_wf": {
                "type": "arbitrary",
                "samples": blackman(
                    rampup_length / (1e9 / ramp_sampling_rate),
                    0.0,
                    chirp_pulse_amplitude,
                ),
                "sampling_rate": ramp_sampling_rate,
            },
            "row_rampdown_wf": {
                "type": "arbitrary",
                "samples": blackman(
                    rampdown_length / (1e9 / ramp_sampling_rate),
                    chirp_pulse_amplitude,
                    0.0,
                ),
                "sampling_rate": ramp_sampling_rate,
            },
            "col_rampup_wf": {
                "type": "arbitrary",
                "samples": blackman(
                    rampup_length / (1e9 / ramp_sampling_rate),
                    0.0,
                    chirp_pulse_amplitude,
                ),
                "sampling_rate": ramp_sampling_rate,
            },
            "col_rampdown_wf": {
                "type": "arbitrary",
                "samples": blackman(
                    rampdown_length / (1e9 / ramp_sampling_rate),
                    chirp_pulse_amplitude,
                    0.0,
                ),
                "sampling_rate": ramp_sampling_rate,
            },
        },
        "digital_waveforms": {"ON": {"samples": [(1, 0)]}},
        "integration_weights": {
            "constant_weights": {
                "cosine": [(1.0, readout_len)],
                "sine": [(0.0, readout_len)],
            },
            "cosine_weights": {
                "cosine": [(1.0, readout_len)],
                "sine": [(0.0, readout_len)],
            },
            "sine_weights": {
                "cosine": [(0.0, readout_len)],
                "sine": [(1.0, readout_len)],
            },
        },
    }

    config = controller_config | logical_config
    return config


config = build_config()

# %%
