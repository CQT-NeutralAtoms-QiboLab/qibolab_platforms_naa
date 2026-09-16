"""Platform-level operations for the NAA platform.

:func:`rearrange_atoms` is the prototype command that performs neutral-atom
rearrangement by running the *existing* QUA sorting engine (in ``operations/
qm_sorting``) **through** the qibolab NAA platform — i.e. over the platform's own
Quantum Machines connection, via the controller seam
:meth:`QmController.execute_raw_qua`. The QUA is the engine; qibolab is the driver.

Transient phase (current): the QUA program is paired with the sorting pack's own
hand-written config (``qm_sorting/configuration.py``), passed explicitly to the
seam. Once the platform emits a *superset* config that also covers the sorting
program's elements, that config replaces the pack's here and the same seam call
runs against ``platform``'s generated config instead.
"""

import importlib.util
import sys
from pathlib import Path

import numpy as np

from qibolab import create_platform
from qibolab._core.instruments.qm import QmController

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


def build_qm_sorting_program(cfg, builder, *, seed=None):
    """Assemble the explicit inputs and build the ``atom_sorting`` QUA program.

    Mirrors the standalone-run assembly in ``qm_sorting/07`` (its ``__main__``):
    centered target pattern, random initial occupation, single collision-free
    piecewise-chirp run with raw-ADC acquisition. Returns ``(program, context)``
    where ``context`` holds the Python-side arrays a caller may want for later
    post-processing (occupation, target, target frequencies).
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
    atom_target_list = np.ones((nb_of_rows, nb_of_cols), dtype=int)
    atom_target_list[:n_border, :] = 0
    atom_target_list[-n_border:, :] = 0
    atom_target_list[:, :n_border] = 0
    atom_target_list[:, -n_border:] = 0

    # Random initial occupation (optionally seeded for reproducibility).
    if seed is not None:
        np.random.seed(seed)
    atom_location_list = [
        list(map(int, np.random.choice([0, 1], size=nb_of_cols, p=[0.4, 0.6]))) for _ in range(nb_of_rows)
    ]
    atom_location_list_1d = [j for sub in atom_location_list for j in sub]

    atom_target_1d_python = [j for sub in atom_target_list for j in sub]
    target_frequencies_full_python = [
        [int(_column_IFs[i]) if atom_target_list[j][i] else 0 for i in range(len(atom_target_list[0]))]
        for j in range(nb_of_rows)
    ]
    target_frequencies_1d = [j for sub in target_frequencies_full_python for j in sub]

    # Transient phase: address the pack's own QUA element names (the program runs
    # against the pack config). Step 4 switches these to the platform element keys.
    col_element_names = [f"col_AOD_{i + 1}" for i in range(total_number_of_tweezers)]
    row_element_name = "row_AOD"
    detector_element_name = "detector"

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
        "atom_location_list": atom_location_list,
        "atom_target_list": atom_target_list,
        "target_frequencies_full_python": target_frequencies_full_python,
    }
    return program, context


def _get_qm_controller(platform):
    """Return the platform's :class:`QmController` instrument."""
    for instrument in platform.instruments.values():
        if isinstance(instrument, QmController):
            return instrument
    raise RuntimeError("No QmController found among the platform's instruments.")


def rearrange_atoms(platform, *, seed=None, config=None):
    """Run neutral-atom rearrangement via the existing QUA sorting engine.

    Builds the QUA sorting program from the ``qm_sorting`` pack and executes it
    through the controller seam (:meth:`QmController.execute_raw_qua`) over the
    platform's own connection.

    :param platform: an **already-connected** qibolab platform (this function does
        not manage ``connect()``/``disconnect()`` so it composes inside a larger
        connect -> ... -> disconnect sequence). May also be a platform name, in
        which case it is loaded (but still must be connected by the caller).
    :param seed: optional seed for the random initial occupation.
    :param config: QUA config the program runs against. When ``None`` (transient
        phase) the sorting pack's own config is used; later pass
        ``platform``'s superset config (or leave ``None`` and let the seam use
        ``self.config.asdict()`` once that is the superset).
    :returns: the running ``QmJob`` (result streams: ``data``/``count``/``raw_data``).
    """
    if isinstance(platform, str):
        platform = create_platform(platform)

    cfg, builder = _load_qm_sorting()
    program, _context = build_qm_sorting_program(cfg, builder, seed=seed)

    controller = _get_qm_controller(platform)
    raw_config = cfg.config if config is None else config
    return controller.execute_raw_qua(program, raw_config)
