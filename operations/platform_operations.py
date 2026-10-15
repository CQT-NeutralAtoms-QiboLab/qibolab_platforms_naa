"""Platform-level operations for the NAA platform.

:func:`rearrange_atoms` performs neutral-atom rearrangement by running the QUA
sorting engine selected by :data:`_BUILDER_FILE` (in ``operations/qm_sorting``)
**through** the qibolab NAA platform — i.e. over the platform's own
Quantum Machines connection, via the controller seam
:meth:`QmController.execute_raw_qua`. The QUA is the engine; qibolab is the driver.

The program addresses the platform's own element keys, and runs against the
platform-owned ``superset_config`` (the platform layout from
:func:`build_platform_config` merged with the sorting engine's operations/pulses/
waveforms via :func:`merge_qm_sorting_config`). Both 07 and 08 implement one common
platform contract; changing :data:`_BUILDER_FILE` is the only algorithm switch.
"""

import copy
import importlib.util
import sys
from pathlib import Path

from qibolab import create_platform
from qibolab._core.instruments.qm import QmController
from qibolab._core.instruments.qm.config import Configuration

_QM_SORTING = Path(__file__).parent / "qm_sorting"
_BUILDER_FILE = _QM_SORTING / "08_atom_btc_sorting.py"


def _load_qm_sorting():
    """Import the qm_sorting pack and return ``(configuration_module, builder_module)``.

    The pack's modules import each other by bare name (``from configuration import
    *``), so the pack directory must be on ``sys.path``. Sorter filenames start with
    digits and are loaded by path. The selected module must implement
    ``build_platform_program`` and ``reconstruct_platform_result``.
    """
    pack = str(_QM_SORTING)
    if pack not in sys.path:
        sys.path.insert(0, pack)

    import configuration as cfg  # pack module (importable: builds config, no connection)

    spec = importlib.util.spec_from_file_location("qm_sorting_atom_sorting", _BUILDER_FILE)
    builder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(builder)
    required = ("build_platform_program", "reconstruct_platform_result")
    missing = [name for name in required if not callable(getattr(builder, name, None))]
    if missing:
        raise RuntimeError(
            f"sorting module {_BUILDER_FILE.name!r} does not implement the common "
            f"platform contract; missing: {', '.join(missing)}"
        )
    return cfg, builder


def build_qm_sorting_program(
    cfg,
    builder,
    *,
    col_element_names,
    row_element_names,
    detector_element_name,
    seed=None,
    atom_initial_occupation=None,
    atom_target_occupation=None,
    raw_adc_acquisition=False,
):
    """Delegate platform assembly to the selected sorter module.

    Both 07 and 08 implement the same contract.  Consequently
    :data:`_BUILDER_FILE` is the only algorithm selector in the platform layer.
    """
    return builder.build_platform_program(
        cfg,
        col_element_names=col_element_names,
        row_element_names=row_element_names,
        detector_element_name=detector_element_name,
        seed=seed,
        atom_initial_occupation=atom_initial_occupation,
        atom_target_occupation=atom_target_occupation,
        raw_adc_acquisition=raw_adc_acquisition,
    )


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
    maps to the tweezer whose core is ``col_AOD_{i+1}``. All row selectors are
    returned; 07 uses the first and 08 uses the full list.
    """
    channels = controller.channels
    col_names = sorted(c for c in channels if c.startswith("col_selector_"))
    row_names = sorted(c for c in channels if c.startswith("row_selector_"))
    if not col_names or not row_names:
        raise RuntimeError("platform declares no col_selector_*/row_selector_* tones.")
    return col_names, row_names, "detector"


def rearrange_atoms(
    platform,
    *,
    seed=None,
    config=None,
    atom_initial_occupation=None,
    atom_target_occupation=None,
    raw_adc_acquisition=False,
):
    """Run neutral-atom rearrangement via the selected QUA sorting engine.

    Builds the QUA sorting program from the ``qm_sorting`` pack (addressing the
    platform's own element keys) and executes it through the controller seam
    (:meth:`QmController.execute_raw_qua`) over the platform's own connection,
    against the platform-owned ``superset_config``.

    :param platform: an **already-connected** qibolab platform (this function does
        not manage ``connect()``/``disconnect()`` so it composes inside a larger
        connect -> ... -> disconnect sequence). May also be a platform name, in
        which case it is loaded (but still must be connected by the caller).
    :param seed: optional seed for the random initial occupation.
    :param atom_initial_occupation: optional camera/caller-provided occupation grid;
        when omitted the selected sorter creates a seeded synthetic grid.
    :param atom_target_occupation: optional target grid; when omitted the selected
        sorter creates the centered default target.
    :param raw_adc_acquisition: legacy diagnostic acquisition, disabled by default;
        it is not used to determine NAA occupation.
    :param config: QUA config to run against. When ``None`` the controller's held
        ``superset_config`` (built once at platform build) is used; pass an explicit
        config to run against a specific one instead (e.g. a previous command's
        ``controller.last_config``).
    :returns: ``(job, context)`` where ``job`` is the running ``QmJob`` (result
        streams ``data``/``count`` and sorter-specific diagnostics) and ``context``
        holds the common Python-side occupation arrays plus sorter metadata.
    """
    if isinstance(platform, str):
        platform = create_platform(platform)

    # Reconcile the sorting pack's layout globals (and cfg.config) to the platform
    # before anything reads cfg: the platform is the single source of truth.
    sync_cfg_from_platform(platform)

    controller = _get_qm_controller(platform)
    col_element_names, row_element_names, detector_element_name = _platform_element_names(
        controller
    )

    cfg, builder = _load_qm_sorting()
    program, context = build_qm_sorting_program(
        cfg,
        builder,
        col_element_names=col_element_names,
        row_element_names=row_element_names,
        detector_element_name=detector_element_name,
        seed=seed,
        atom_initial_occupation=atom_initial_occupation,
        atom_target_occupation=atom_target_occupation,
        raw_adc_acquisition=raw_adc_acquisition,
    )

    # config=None -> the seam uses the controller's held superset_config (set at
    # platform build), the single source of truth for the layout.
    job = controller.execute_raw_qua(program, config)
    return job, context
