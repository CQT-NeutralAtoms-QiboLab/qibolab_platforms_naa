"""Platform-level operations for the NAA platform.

:func:`rearrange_atoms` is the prototype command that performs neutral-atom
rearrangement by running the *existing* QUA sorting engine (in ``operations/
qm_sorting``) **through** the qibolab NAA platform — i.e. over the platform's own
Quantum Machines connection, via the controller seam
:meth:`QmController.execute_raw_qua`. The QUA is the engine; qibolab is the driver.

The program addresses the platform's own element keys, and runs against the
platform-owned ``superset_config`` (the platform layout from
:func:`build_platform_config` merged with the sorting engine's operations/pulses/
waveforms via :func:`merge_qm_sorting_config`). Step 6 will make the controller
hold this superset so ``execute()`` uses it too; for now ``rearrange_atoms`` builds
it and passes it to the seam explicitly.
"""

import copy
import importlib.util
import sys
from pathlib import Path

import numpy as np

from qibolab import create_platform
from qibolab._core.instruments.qm import QmController
from qibolab._core.instruments.qm.config import Configuration

_QM_SORTING = Path(__file__).parent / "qm_sorting"
_BUILDER_FILE = _QM_SORTING / "07_atom_row_by_row_sorting.py"


def _load_qm_sorting():
    """Import the qm_sorting pack and return ``(configuration_module, builder_module)``.

    The pack's modules import each other by bare name (``from configuration import
    *``), so the pack directory must be on ``sys.path``. The program builder lives
    in a file whose name starts with a digit — not a valid module name for a normal
    ``import`` — so it is loaded by file path via ``importlib``.
    """
    pack = str(_QM_SORTING)
    if pack not in sys.path:
        sys.path.insert(0, pack)

    import configuration as cfg  # pack module (importable: builds config, no connection)

    spec = importlib.util.spec_from_file_location("qm_sorting_atom_sorting", _BUILDER_FILE)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    return cfg, builder


def build_qm_sorting_program(
    cfg,
    builder,
    *,
    col_element_names,
    row_element_name,
    detector_element_name,
    seed=None,
):
    """Assemble the explicit inputs and build the ``atom_sorting`` QUA program.

    Mirrors the standalone-run assembly in ``qm_sorting/07`` (its ``__main__``):
    centered target pattern, random initial occupation, single collision-free
    piecewise-chirp run with raw-ADC acquisition. Returns ``(program, context)``
    where ``context`` holds the Python-side arrays a caller may want for later
    post-processing (occupation, target, target frequencies).

    The QUA element names the program plays on are passed in (the platform element
    keys, e.g. ``col_selector_01..14`` / ``row_selector_01`` / ``detector``), so the
    program drives exactly the elements the platform declares.
    """
    # Run configuration — matches the pack's standalone defaults.
    collision_free = True
    piecewise_chirp = True
    analog_occupation_matrix = False
    raw_adc_acquisition = True
    single_run = True
    maximum_chirp_rate = None
    simulation = False
    nb_of_segments = 10

    nb_of_rows = cfg.nb_of_rows
    nb_of_cols = cfg.nb_of_cols
    total_number_of_tweezers = cfg.total_number_of_tweezers
    _column_IFs = cfg.column_IFs[:nb_of_cols]
    _row_IFs = cfg.row_IFs[:nb_of_rows]

    # Centered target pattern.
    n_border = (nb_of_cols - total_number_of_tweezers) // 2
    atom_target_occupation = np.ones((nb_of_rows, nb_of_cols), dtype=int)
    atom_target_occupation[:n_border, :] = 0
    atom_target_occupation[-n_border:, :] = 0
    atom_target_occupation[:, :n_border] = 0
    atom_target_occupation[:, -n_border:] = 0

    # Random initial occupation (optionally seeded for reproducibility).
    if seed is not None:
        np.random.seed(seed)
    atom_initial_occupation = [
        list(map(int, np.random.choice([0, 1], size=nb_of_cols, p=[0.4, 0.6]))) for _ in range(nb_of_rows)
    ]
    atom_location_list_1d = [j for sub in atom_initial_occupation for j in sub]

    atom_target_1d_python = [j for sub in atom_target_occupation for j in sub]
    target_frequencies_full_python = [
        [int(_column_IFs[i]) if atom_target_occupation[j][i] else 0 for i in range(len(atom_target_occupation[0]))]
        for j in range(nb_of_rows)
    ]
    target_frequencies_1d = [j for sub in target_frequencies_full_python for j in sub]

    if len(col_element_names) < total_number_of_tweezers:
        raise ValueError(
            f"need at least {total_number_of_tweezers} column element names, "
            f"got {len(col_element_names)}"
        )

    program = builder.build_atom_sorting(
        atom_location_list_1d=atom_location_list_1d,
        atom_target_1d_python=atom_target_1d_python,
        target_frequencies_1d=target_frequencies_1d,
        row_IFs=_row_IFs,
        column_IFs=_column_IFs,
        phases_list=cfg.phases_list,
        nb_of_rows=nb_of_rows,
        nb_of_cols=nb_of_cols,
        total_number_of_tweezers=total_number_of_tweezers,
        nb_of_segments=nb_of_segments,
        aod_const_len=cfg.aod_const_len,
        maximum_chirp_rate=maximum_chirp_rate,
        collision_free=collision_free,
        piecewise_chirp=piecewise_chirp,
        analog_occupation_matrix=analog_occupation_matrix,
        raw_adc_acquisition=raw_adc_acquisition,
        single_run=single_run,
        simulation=simulation,
        col_element_names=col_element_names,
        row_element_name=row_element_name,
        detector_element_name=detector_element_name,
        threshold=cfg.threshold,
    )
    context = {
        "atom_initial_occupation": atom_initial_occupation,
        "atom_target_occupation": atom_target_occupation,
        "target_frequencies_full_python": target_frequencies_full_python,
    }
    return program, context


def _get_qm_controller(platform):
    """Return the platform's :class:`QmController` instrument."""
    for instrument in platform.instruments.values():
        if isinstance(instrument, QmController):
            return instrument
    raise RuntimeError("No QmController found among the platform's instruments.")


def build_platform_config(platform):
    """Build the platform's own QUA config dict, with no hardware and no sequence.

    Configures every platform channel (that has a matching entry in
    ``parameters.configs``) into an *isolated* ``Configuration`` and returns its
    ``.asdict()``. The controller's live ``config`` is swapped out for a fresh one
    and restored in a ``finally``, so this leaves the working config untouched (no
    pollution): the returned dict is the platform layout only (elements, ports,
    cores), with empty operations, exactly what the merge starts from.
    """
    controller = _get_qm_controller(platform)
    configs = platform.parameters.configs
    saved = controller.config
    controller.config = Configuration()
    try:
        for ch_id in controller.channels:
            if ch_id in configs:
                controller.configure_channel(ch_id, configs)
        return controller.config.asdict()
    finally:
        controller.config = saved


def merge_qm_sorting_config(platform_config, sorting_config):
    """Return the superset config: platform layout + the sorting engine's operations.

    The platform is the single source of truth for the layout (controllers, fems,
    elements, ports, cores). This copies the sorting operations from the pack's
    representative elements onto the matching platform elements by role, and unions
    the pack's top-level ``pulses`` / ``waveforms`` / ``integration_weights`` /
    ``digital_waveforms``. It never adds an element or a core: every operation
    attaches to an element the platform already declares, so the core budget is
    exactly the platform's.

    :param platform_config: dict from :func:`build_platform_config`.
    :param sorting_config: the pack's QUA config dict (``configuration.config``).
    :returns: a new superset dict; the inputs are not mutated.
    """
    superset = copy.deepcopy(platform_config)
    s_elements = sorting_config.get("elements", {})

    # Operation maps taken from the pack's representative elements. Every column
    # tone shares the same operations, likewise the row and the detector.
    try:
        col_ops = s_elements["col_AOD_1"]["operations"]
        row_ops = s_elements["row_AOD"]["operations"]
        det_ops = s_elements["detector"]["operations"]
    except KeyError as exc:
        raise KeyError(
            f"sorting_config is missing an expected element/operations: {exc}"
        ) from exc

    for name, elem in superset.get("elements", {}).items():
        ops = elem.setdefault("operations", {})
        if name.startswith("col_selector_"):
            ops.update(col_ops)
        elif name.startswith("row_selector_"):
            ops.update(row_ops)
        elif name == "detector":
            ops.update(det_ops)

    # Union the top-level sections the platform lacks (do not overwrite anything the
    # platform already declares). These carry the pulses/waveforms the operations
    # above reference.
    for section in ("pulses", "waveforms", "integration_weights", "digital_waveforms"):
        source = sorting_config.get(section, {})
        target = superset.setdefault(section, {})
        for key, value in source.items():
            target.setdefault(key, copy.deepcopy(value))

    return superset

def sync_cfg_from_platform(platform):
    """Rewrite the sorting pack's hardware/layout globals from the platform, then rebuild.

    The platform (``naa/platform.py`` + ``parameters.json``) is the single source of
    truth for the hardware **placement + counts**. The pack's ``configuration.py``
    still carries DEFAULT layout values; this reconciles the subset that genuinely
    exists on the platform by reading its declared channels and overwriting the
    matching ``cfg`` globals in place, then calling ``cfg.build_config()`` so
    ``cfg.config`` is consistent with the writes (print it and the FEMs/ports match
    the platform).

    Synced from the platform: ``column_tones`` (one ``(slot, port, core, IF)`` per
    column tweezer), ``total_number_of_tweezers``, and the ``LF_ROW``/``LF_COL``/
    ``LF_TRIG``/``LF_RO``/``LF_LOOPBACK`` layout. Per-tone IF stays sourced from the
    pack's ``column_IFs`` (a deferred experiment-spec), only the placement is from the
    platform. Everything else in ``configuration.py`` is left untouched (see
    ``build_config``'s docstring for the full experiment-spec list).

    Call it at the point of use (start of ``rearrange_atoms``) so ``cfg`` always
    matches the platform actually in hand.

    :param platform: an already-built NAA platform.
    :returns: the ``cfg`` module (same cached object the program builder reads).
    """
    controller = _get_qm_controller(platform)
    channels = controller.channels
    cfg, _ = _load_qm_sorting()

    col_names = sorted(n for n in channels if n.startswith("col_selector_"))
    row_names = sorted(n for n in channels if n.startswith("row_selector_"))
    trig_names = sorted(n for n in channels if n.startswith("trig_"))
    if not col_names or not row_names:
        raise RuntimeError("platform declares no col_selector_*/row_selector_* tones.")

    # Columns -> the per-tone list that drives build_config. Index i (sorted col
    # name) maps to tweezer i, so its IF is the pack's column_IFs[i] (placement from
    # the platform, frequency still pack-owned).
    column_tones = []
    for i, name in enumerate(col_names):
        ch = channels[name]
        slot = int(ch.device.split("/")[1])
        port = int(ch.path)
        column_tones.append((slot, port, ch.core, cfg.column_IFs[i]))
    cfg.column_tones = column_tones
    cfg.total_number_of_tweezers = len(column_tones)
    # LF_COL kept as {slot: port} for the distinct column slots (its only remaining
    # use is combiner_rescaling length = number of column FEMs).
    cfg.LF_COL = {slot: port for slot, port, _core, _IF in column_tones}

    # Row selector.
    row_ch = channels[row_names[0]]
    cfg.LF_ROW = {int(row_ch.device.split("/")[1]): int(row_ch.path)}

    # TTL triggers: group digital ports by slot -> {slot: [ports]}.
    trig_map = {}
    for name in trig_names:
        ch = channels[name]
        trig_map.setdefault(int(ch.device.split("/")[1]), []).append(int(ch.path))
    cfg.LF_TRIG = trig_map

    # Readout: detector analog input port.
    det = channels["detector"]
    cfg.LF_RO = (int(det.device.split("/")[1]), int(det.path))

    # Loopback: output side is the tone named by the loopback channel's ``probe``.
    lb = channels["loopback"]
    probe = channels[lb.probe]
    cfg.LF_LOOPBACK = [
        (int(probe.device.split("/")[1]), int(probe.path)),
        cfg.LF_RO,
    ]

    # Regenerate cfg.config from the synced globals.
    cfg.build_config()
    return cfg



def _platform_element_names(controller):
    """Return the platform's tone/acquisition element names the sorting run uses.

    Columns are returned zero-padded and sorted (``col_selector_01..NN``) so index i
    maps to the tweezer whose core is ``col_AOD_{i+1}``; the single row selector and
    the ``detector`` acquisition element are returned too.
    """
    channels = controller.channels
    col_names = sorted(c for c in channels if c.startswith("col_selector_"))
    row_names = sorted(c for c in channels if c.startswith("row_selector_"))
    if not col_names or not row_names:
        raise RuntimeError("platform declares no col_selector_*/row_selector_* tones.")
    return col_names, row_names[0], "detector"


def rearrange_atoms(platform, *, seed=None, config=None):
    """Run neutral-atom rearrangement via the existing QUA sorting engine.

    Builds the QUA sorting program from the ``qm_sorting`` pack (addressing the
    platform's own element keys) and executes it through the controller seam
    (:meth:`QmController.execute_raw_qua`) over the platform's own connection,
    against the platform-owned ``superset_config``.

    :param platform: an **already-connected** qibolab platform (this function does
        not manage ``connect()``/``disconnect()`` so it composes inside a larger
        connect -> ... -> disconnect sequence). May also be a platform name, in
        which case it is loaded (but still must be connected by the caller).
    :param seed: optional seed for the random initial occupation.
    :param config: QUA config to run against. When ``None`` the controller's held
        ``superset_config`` (built once at platform build) is used; pass an explicit
        config to run against a specific one instead (e.g. a previous command's
        ``controller.last_config``).
    :returns: ``(job, context)`` where ``job`` is the running ``QmJob`` (result
        streams ``data``/``count``/``raw_data``) and ``context`` holds the Python-side
        arrays for post-processing (``atom_initial_occupation``,
        ``atom_target_occupation``, ``target_frequencies_full_python``).
    """
    if isinstance(platform, str):
        platform = create_platform(platform)

    # Reconcile the sorting pack's layout globals (and cfg.config) to the platform
    # before anything reads cfg: the platform is the single source of truth.
    sync_cfg_from_platform(platform)

    controller = _get_qm_controller(platform)
    col_element_names, row_element_name, detector_element_name = _platform_element_names(
        controller
    )

    cfg, builder = _load_qm_sorting()
    program, context = build_qm_sorting_program(
        cfg,
        builder,
        col_element_names=col_element_names,
        row_element_name=row_element_name,
        detector_element_name=detector_element_name,
        seed=seed,
    )

    # config=None -> the seam uses the controller's held superset_config (set at
    # platform build), the single source of truth for the layout.
    job = controller.execute_raw_qua(program, config)
    return job, context
