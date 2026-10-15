# %%
# !%load_ext autoreload
# !%autoreload 2
"""Balance-then-Compress (BTC) atom rearrangement (QUA engine).

Extends the row-by-row engine of ``07_atom_row_by_row_sorting.py`` into a complete
two-phase 2-D sorter. The row-by-row engine can only fill a target row with atoms
that are already in that row. BTC first redistributes atoms *between* columns with
row moves, so that every target column holds enough atoms, and then compresses each
target column with column moves:

* **Phase 1 — row balancing (row moves: one row tone, many column tones).** Rows are
  processed in order. Row ``r`` sends ``t_r = min(k_r, #columns still short, #tones)``
  of its ``k_r`` atoms into the target columns with the largest remaining deficit
  (``needed[c] - atoms already in column c``). The move itself is done by the
  *unchanged* ``assign_tweezers_to_atoms_collision_free`` macro; only the per-row
  target vector is computed by BTC. Atoms that are not needed stay where they are.
* **Phase 2 — column compression (column moves: one column tone, many row tones).**
  Every target column is compacted onto its target rows with the same
  collision-free macro, applied along the column.

For a rectangular target of ``h`` rows x ``w`` columns this succeeds (ignoring
transport loss) whenever ``sum_r min(k_r, w) >= w * h``, i.e. essentially whenever
the array holds ``N >= w * h`` atoms. The row-by-row engine instead needs every
target row to hold ``>= w`` atoms by itself. All moves are order-preserving within
one line, so tones never cross and no static atom is swept over (checked
numerically on the Python mirror of the collision-free macro).

Like 07, the QUA program building is a reusable function,
:func:`build_atom_sorting_btc`, and every input is passed explicitly. Importing this
module has no side effects beyond definitions (and loading 07 for its plotting
helpers). The standalone run lives under ``if __name__ == "__main__":``.

What is reused, what is new
---------------------------
Reused unchanged from ``array_sorting_macros.py``: ``find_number_of_tweezers``,
``assign_tweezers_to_atoms_collision_free``, ``calculate_pulse_length``,
``calculate_chirp_rates``, ``calculate_piecewise_chirp_rates``,
``set_tweezers_frequencies_and_phases``, ``analog_readout``, ``print_2d``.
Reused from ``07_atom_row_by_row_sorting.py``: ``atom_occupation_matrix``,
``plot_atom_occupation_matrix``, ``plot_atom_sorting_spectrogram_row``,
``OCCUPATION_MATRIX_KINDS``.

NEW operations defined in this file (search for "NEW"):

* QUA macros: :func:`btc_row_targets`, :func:`add_row_to_band_counts`,
  :func:`get_current_column`, :func:`update_line_occupancy`,
  :func:`play_line_move` (plus the Python-level helper :func:`line_chirp_rates`).
* Config operation: :func:`add_btc_row_tone_elements`. It adds the extra row tones
  (``row_AOD_2..N``) that column moves need. Each one shares its real-time core with
  a column tone (``col_AOD_k``), because the two are never played at the same time.
* Python mirror / post-processing: :func:`collision_free_assignment_python`,
  :func:`plan_btc_python`, :func:`reconstruct_btc_occupation`,
  :func:`compare_btc_run_with_plan`, :func:`plot_btc_results`,
  :func:`save_btc_plot_data`.
* Common platform contract: :func:`build_platform_program` and
  :func:`reconstruct_platform_result`. The public operation remains
  ``platform_operations.rearrange_atoms`` for both 07 and 08.

Adaptations with respect to 07 (why the code differs where it does)
-------------------------------------------------------------------
1. **Occupancy is tracked in QUA.** Phase 2 needs the occupancy produced by phase 1,
   so the occupancy array is updated after every line move
   (:func:`update_line_occupancy`). It is re-initialised at the start of every
   ``while_`` iteration, because a ``declare(..., value=...)`` is only initialised
   once per program.
2. **Element roles swap in phase 2.** The play block of 07 is factored into
   :func:`play_line_move`, parameterised by a static tone and a list of moving
   tones. Row moves use ``(row tone, column tones)`` and column moves use
   ``(first column tone, row tones)``.
3. **Per-site phases.** 07 indexes ``phases_list`` (length
   ``total_number_of_tweezers``) by the *site* index, which runs up to
   ``nb_of_cols - 1``. That reads beyond the array when ``nb_of_cols >
   total_number_of_tweezers``. Here phases are passed per site: ``column_phases``
   has length ``nb_of_cols`` and ``row_phases`` has length ``nb_of_rows``.
4. **Collision-free assignment only.** Phase-1 targets are arbitrary subsets of the
   target columns. The simple ``assign_tweezers_to_atoms`` is only safe for
   left-compact targets, so there is no ``collision_free`` switch.
5. ``analog_readout`` is called with its ``data_stream`` argument (07 omits it) and
   writes to a dedicated ``occupation`` stream, so ``data``/``count`` keep the same
   meaning as in 07.
6. Result streams: ``data`` and ``count`` hold the move pairs and per-line counts
   of the collision-free macro, exactly as in 07, but for ``nb_of_rows`` row moves
   followed by one column move per target column. ``occupancy`` holds the tracked
   occupancy after phase 1 and after phase 2 (for verification against
   :func:`plan_btc_python`). ``raw_data`` holds one ADC trace per line move.

The platform owns the element layout. Selecting this module through
``platform_operations._BUILDER_FILE`` is the only 07/08 algorithm switch.

Hardware / FEM layout note
--------------------------
The initial platform integration is intentionally a **single-LF-FEM, 1 GS/s**
prototype.  It places all column and row elements on the same controller/FEM and
shares cores pairwise: ``row_selector_k`` (k >= 2) reuses the ``col_AOD_k`` core
assigned to ``col_selector_k``.  This is valid only while the two elements of every
pair remain on the same controller and FEM and are never played at the same time.
Phase 1 plays the column member of each pair; phase 2 plays the row member.  At
1 GS/s each phase uses 15 cores.  Raising the relevant LF-FEM outputs to 2 GS/s
would double their core use and this mapping would no longer fit.

A future two-FEM layout must be treated as both a platform/configuration change
and a physical RF-routing change, not as a rename inside this sorter.  The cleanest
two-FEM option is normally to keep all column tones on one FEM and move all row
tones to the second FEM, using 14 cores on each and eliminating row/column core
sharing.  The row-AOD RF cable must then be physically connected to the selected
output of the second FEM, and cross-FEM alignment latency must be characterized.
If row tones are instead produced by outputs on several FEMs, those physical RF
outputs must be externally combined (or otherwise routed) before the row AOD;
QUA/configuration cannot route an output from one FEM through another FEM's port.

Compilation proves that QOP accepts the logical config/program.  Simulator samples
can verify which logical FEM/port produces each waveform.  Neither proves the
actual laboratory cabling or RF-combiner path: before using a two-FEM layout,
inspect the relevant physical outputs on a scope (and verify the downstream cable/
combiner/AOD connection).  Keep this distinction explicit in the integration and
hardware acceptance tests.

The platform-facing path does not infer occupation from an analog measurement.
It receives the initial occupation from the caller (eventually from imaging), or
uses a synthetic matrix for offline development.  Legacy analog-readout and raw-ADC
diagnostic machinery remains available inside the standalone engine, but both are
disabled by the common platform adapter and sorting does not depend on them.
"""
# %%
import copy
import importlib.util
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from array_sorting_macros import *
from configuration import *
from qm import QuantumMachinesManager, SimulationConfig, generate_qua_script
from qm.qua import *

_THIS_DIR = Path(__file__).resolve().parent


def _load_row_sorting_module():
    """Load ``07_atom_row_by_row_sorting.py`` by path (its name starts with a digit) to reuse its helpers."""
    spec = importlib.util.spec_from_file_location("qm_sorting_row_by_row", _THIS_DIR / "07_atom_row_by_row_sorting.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_row_sorting = _load_row_sorting_module()
atom_occupation_matrix = _row_sorting.atom_occupation_matrix
plot_atom_occupation_matrix = _row_sorting.plot_atom_occupation_matrix
plot_atom_sorting_spectrogram_row = _row_sorting.plot_atom_sorting_spectrogram_row
OCCUPATION_MATRIX_KINDS = _row_sorting.OCCUPATION_MATRIX_KINDS

BTC_PLOT_DATA_FILE = save_dir / "atom_btc_sorting_plot_data.npz"


#####################################################
# Python mirror of the QUA logic (planning / checks) #
#####################################################


def btc_band(atom_target_occupation):
    """Return ``(band_columns, band_needed)``: the target columns and how many target sites each holds."""
    target = np.asarray(atom_target_occupation, dtype=int)
    band_columns = [int(c) for c in np.flatnonzero(target.sum(axis=0))]
    band_needed = [int(target[:, c].sum()) for c in band_columns]
    return band_columns, band_needed


def collision_free_assignment_python(atoms, targets, max_tweezers):
    """NEW (Python mirror). Line-by-line mirror of ``assign_tweezers_to_atoms_collision_free``.

    :param atoms: 0/1 occupancy of one line (row or column).
    :param targets: 0/1 target pattern of the same line.
    :param max_tweezers: number of available moving tones.
    :return: list of ``(source_index, target_index)`` pairs, in the order the QUA macro saves them.
    """
    atoms = [int(a) for a in atoms]
    targets = [int(t) for t in targets]
    line_length = len(atoms)
    nb_of_tweezers = min(sum(atoms), sum(targets), max_tweezers)
    moves = []
    previous_atom = -1
    target_index = 0
    for atoms_assigned in range(nb_of_tweezers):
        current_is_assigned = False
        while targets[target_index] == 0:
            target_index += 1
        nb_of_atoms_to_assign = nb_of_tweezers - atoms_assigned
        trial_atom = target_index
        while trial_atom > previous_atom and not current_is_assigned:
            nb_of_atoms_to_the_right = sum(atoms[trial_atom:])
            if nb_of_atoms_to_the_right >= nb_of_atoms_to_assign and atoms[trial_atom] == 1:
                previous_atom = trial_atom
                current_is_assigned = True
            trial_atom -= 1
        if not current_is_assigned:
            trial_atom = max(previous_atom + 1, target_index + 1)
            while trial_atom < line_length and not current_is_assigned:
                if atoms[trial_atom] == 1:
                    previous_atom = trial_atom
                    current_is_assigned = True
                trial_atom += 1
        if current_is_assigned:
            moves.append((previous_atom, target_index))
            target_index += 1
    return moves


def _btc_row_target_python(row_occupancy, band_columns, band_needed, band_counts, max_tweezers):
    """Python mirror of :func:`btc_row_targets` (same keys, same choice)."""
    nb_of_cols = len(row_occupancy)
    keys = []
    for col, needed, count in zip(band_columns, band_needed, band_counts):
        deficit = needed - count
        if deficit > 0:
            keys.append(deficit * (2 * nb_of_cols) + row_occupancy[col] * nb_of_cols + (nb_of_cols - 1 - col))
        else:
            keys.append(-1)
    n_choose = min(int(sum(row_occupancy)), sum(k > 0 for k in keys), max_tweezers)
    row_target = [0] * nb_of_cols
    for k in sorted(range(len(keys)), key=lambda i: -keys[i])[:n_choose]:
        row_target[band_columns[k]] = 1
    return row_target


def _apply_line_moves(occupancy, moves, axis, line):
    """Apply one simultaneous line move to a count matrix (sources cleared first, then destinations)."""
    for src, _ in moves:
        if axis == "row":
            occupancy[line, src] -= 1
        else:
            occupancy[src, line] -= 1
    for _, dst in moves:
        if axis == "row":
            occupancy[line, dst] += 1
        else:
            occupancy[dst, line] += 1


def plan_btc_python(atom_initial_occupation, atom_target_occupation, nb_of_col_tweezers, nb_of_row_tweezers):
    """NEW (Python mirror). Plan the BTC sort exactly as the QUA program executes it.

    :param atom_initial_occupation: 2D 0/1 initial occupation (rows x cols).
    :param atom_target_occupation: 2D 0/1 target occupation (rows x cols).
    :param nb_of_col_tweezers: number of column tones (moving tones of phase 1).
    :param nb_of_row_tweezers: number of row tones (moving tones of phase 2).
    :return: dict with ``phase1_row_targets`` (rows x cols), ``moves`` (list of
        ``(axis, line, pairs)`` in execution order), ``atom_intermediate_occupation``
        (after phase 1), ``atom_final_occupation`` (site counts, 2 = double occupancy),
        ``band_columns``, ``band_needed``, ``success`` and ``sufficient_atoms``
        (``sum_r min(k_r, w) >= sum(needed)``; the exact criterion for rectangular targets).
    """
    occupancy = np.array(atom_initial_occupation, dtype=int)
    target = np.array(atom_target_occupation, dtype=int)
    nb_of_rows, nb_of_cols = occupancy.shape
    band_columns, band_needed = btc_band(target)
    band_counts = [0] * len(band_columns)
    phase1_row_targets = np.zeros_like(occupancy)
    moves = []
    for row in range(nb_of_rows):
        row_target = _btc_row_target_python(list(occupancy[row]), band_columns, band_needed, band_counts, nb_of_col_tweezers)
        phase1_row_targets[row] = row_target
        pairs = collision_free_assignment_python(occupancy[row], row_target, nb_of_col_tweezers) if sum(row_target) else []
        _apply_line_moves(occupancy, pairs, "row", row)
        moves.append(("row", row, pairs))
        band_counts = [count + int(occupancy[row, col]) for count, col in zip(band_counts, band_columns)]
    atom_intermediate_occupation = occupancy.copy()
    for col in band_columns:
        pairs = collision_free_assignment_python(occupancy[:, col], target[:, col], nb_of_row_tweezers)
        _apply_line_moves(occupancy, pairs, "col", col)
        moves.append(("col", col, pairs))
    row_counts = np.asarray(atom_initial_occupation, dtype=int).sum(axis=1)
    width = len(band_columns)
    return {
        "phase1_row_targets": phase1_row_targets,
        "moves": moves,
        "atom_intermediate_occupation": atom_intermediate_occupation,
        "atom_final_occupation": occupancy,
        "band_columns": band_columns,
        "band_needed": band_needed,
        "success": bool(np.all(occupancy[target == 1] == 1) and occupancy.max() <= 1),
        "sufficient_atoms": int(np.minimum(row_counts, width).sum()) >= int(sum(band_needed)),
    }


def reconstruct_btc_occupation(data, count, atom_initial_occupation, band_columns):
    """NEW. Replay the ``data``/``count`` streams of one BTC run.

    The streams hold one entry per line move: ``nb_of_rows`` row moves followed by one
    column move per band column (same ``(from_index, to_index)`` pairs as 07).

    :return: ``(atom_intermediate_occupation, atom_final_occupation)`` as 2D integer
        arrays of site counts (a 2 would reveal a double occupancy).
    """
    data = np.asarray(data, dtype=int)
    occupancy = np.array(atom_initial_occupation, dtype=int)
    nb_of_rows = occupancy.shape[0]
    lines = [("row", r) for r in range(nb_of_rows)] + [("col", c) for c in band_columns]
    if len(count) < len(lines):
        raise ValueError(f"expected {len(lines)} line counts, got {len(count)}")
    atom_intermediate_occupation = None
    cur_idx = 0
    for (axis, line), tot_atom_moved in zip(lines, count[: len(lines)]):
        pairs = data[cur_idx : cur_idx + 2 * tot_atom_moved].reshape((-1, 2))
        _apply_line_moves(occupancy, [tuple(p) for p in pairs], axis, line)
        cur_idx += 2 * tot_atom_moved
        if axis == "row" and line == nb_of_rows - 1:
            atom_intermediate_occupation = occupancy.copy()
    return atom_intermediate_occupation, occupancy


def compare_btc_run_with_plan(data, count, plan, atom_initial_occupation, occupancy_stream=None):
    """NEW. Check that a run (hardware or QM simulator) did exactly what the Python mirror planned.

    :return: dict of booleans (``moves_match``, ``final_match`` and, if the
        ``occupancy`` stream is given, ``qua_tracking_match``).
    """
    expected_pairs = [p for _, _, pairs in plan["moves"] for p in pairs]
    expected_count = [len(pairs) for _, _, pairs in plan["moves"]]
    n_lines = len(expected_count)
    got_count = [int(c) for c in count[:n_lines]]
    got_pairs = [tuple(p) for p in np.asarray(data, dtype=int)[: 2 * sum(got_count)].reshape((-1, 2))]
    _, final = reconstruct_btc_occupation(data, count, atom_initial_occupation, plan["band_columns"])
    report = {
        "moves_match": got_count == expected_count and got_pairs == [tuple(p) for p in expected_pairs],
        "final_match": bool(np.array_equal(final, plan["atom_final_occupation"])),
    }
    if occupancy_stream is not None:
        occ = np.asarray(occupancy_stream, dtype=int).reshape((-1,) + np.shape(atom_initial_occupation))
        report["qua_tracking_match"] = bool(
            np.array_equal(occ[0], plan["atom_intermediate_occupation"])
            and np.array_equal(occ[1], plan["atom_final_occupation"])
        )
    return report


##################################################
# NEW config operation: extra row tones (phase 2) #
##################################################


def add_btc_row_tone_elements(base_config, nb_of_row_tweezers, *, row_element_name="row_AOD", share_cores=True):
    """NEW config operation. Return a copy of ``base_config`` with the extra row tones BTC needs.

    Column moves need several row tones (one per atom moved along the column), but
    ``configuration.py`` declares a single ``row_AOD``. This adds
    ``row_AOD_2 .. row_AOD_{nb_of_row_tweezers}`` on the same row-AOD port, with the
    same operations as ``row_AOD``.

    Core budget: an LF-FEM has 16 cores and 07 already uses 15 (``col_AOD_1..14`` +
    ``row_AOD``). With ``share_cores=True`` the new tone ``row_AOD_k`` reuses core
    ``col_AOD_k``. This is allowed because elements that are never played together may
    share a core: during a column move only ``col_AOD_1`` plays on the column side, and
    during a row move only ``row_AOD`` plays on the row side. ``col_AOD_1`` is never
    shared, because it is the static tone of column moves.  QM's sharing rule requires
    shared elements to belong to the same controller and FEM and prevents them from
    playing concurrently; it does not require them to use the same output port.  The
    single-FEM mapping satisfies those constraints.  With ``share_cores=False`` no
    ``core`` key is set and the compiler allocates cores, which will not fit all 28
    independent tones on one 16-core LF-FEM.

    :param base_config: the QUA config dict (e.g. ``configuration.config``); not mutated.
    :param nb_of_row_tweezers: total number of row tones wanted (including ``row_AOD``).
    :return: a new config dict.
    """
    config_btc = copy.deepcopy(base_config)
    elements = config_btc["elements"]
    base = elements[row_element_name]
    for k in range(2, nb_of_row_tweezers + 1):
        element = copy.deepcopy(base)
        element.pop("core", None)
        if share_cores:
            shared = f"col_AOD_{k}"
            if shared not in elements:
                raise ValueError(f"cannot share core {shared!r}: no such column element (need {nb_of_row_tweezers} column tones)")
            element["core"] = elements[shared].get("core", shared)
        elements[f"{row_element_name}_{k}"] = element
    return config_btc


#############################
# NEW QUA macros (for BTC)  #
#############################


def btc_row_targets(
    this_row,
    nb_of_cols,
    occupancy_full,
    band_columns,
    band_needed,
    band_counts,
    n_band,
    max_nb_of_tweezers,
    column_frequencies,
):
    """
    NEW QUA macro. Builds the phase-1 target of the current row: the row's atoms are sent to the target columns that are
    still short of atoms, largest deficit first. Plays the role of ``get_current_row`` in 07, but the row target is
    computed from the running column counts instead of being read from a fixed target matrix.

    Selection key of band column k (unique, so the choice never depends on how ties are broken):
    ``deficit * 2 * nb_of_cols + (atom already here) * nb_of_cols + (nb_of_cols - 1 - column)``.

    :param this_row: A QUA variable for the current row (int).
    :param nb_of_cols: A python variable for the number of columns in the array (int).
    :param occupancy_full: A 1D QUA vector for the tracked occupation matrix (int, row-major).
    :param band_columns: A 1D QUA vector with the indices of the target columns (int).
    :param band_needed: A 1D QUA vector with the number of target sites in each target column (int).
    :param band_counts: A 1D QUA vector with the atoms already placed in each target column by previous rows (int).
    :param n_band: A python variable for the number of target columns (int).
    :param max_nb_of_tweezers: A python variable for the number of available column tones (int).
    :param column_frequencies: A 1D QUA vector for the column frequencies (int).

    :return: Three QUA 1D vectors for the atom locations, target locations and (compacted) target frequencies of the
        current row, in the same format as ``get_current_row``.
    """
    row_occupancy = declare(int, size=nb_of_cols)
    row_target = declare(int, size=nb_of_cols)
    row_target_frequencies = declare(int, size=nb_of_cols)
    keys = declare(int, size=n_band)
    limits = declare(int, size=3)
    n_choose = declare(int)
    n_candidates = declare(int)
    deficit = declare(int)
    chosen = declare(int)
    freq_count = declare(int)
    col = declare(int)
    k = declare(int)
    # Current row and empty target
    with for_(col, 0, col < nb_of_cols, col + 1):
        assign(row_occupancy[col], occupancy_full[this_row * nb_of_cols + col])
        assign(row_target[col], 0)
    # Selection keys: only columns still short of atoms are candidates
    assign(n_candidates, 0)
    with for_(k, 0, k < n_band, k + 1):
        assign(deficit, band_needed[k] - band_counts[k])
        with if_(deficit > 0):
            assign(
                keys[k],
                deficit * (2 * nb_of_cols)
                + row_occupancy[band_columns[k]] * nb_of_cols
                + (nb_of_cols - 1 - band_columns[k]),
            )
            assign(n_candidates, n_candidates + 1)
        with else_():
            assign(keys[k], -1)
    # Number of atoms sent into target columns: min(atoms in row, columns still short, tones)
    assign(limits[0], Math.sum(row_occupancy))
    assign(limits[1], n_candidates)
    assign(limits[2], max_nb_of_tweezers)
    assign(n_choose, Math.min(limits))
    # Pick the n_choose largest keys
    with for_(k, 0, k < n_choose, k + 1):
        assign(chosen, Math.argmax(keys))
        assign(row_target[band_columns[chosen]], 1)
        assign(keys[chosen], -1)
    # Compacted target frequencies (same convention as get_current_row)
    assign(freq_count, 0)
    with for_(col, 0, col < nb_of_cols, col + 1):
        with if_(row_target[col] == 1):
            assign(row_target_frequencies[freq_count], column_frequencies[col])
            assign(freq_count, freq_count + 1)
    return row_occupancy, row_target, row_target_frequencies


def add_row_to_band_counts(this_row, nb_of_cols, occupancy_full, band_columns, band_counts, n_band):
    """
    NEW QUA macro. After a row move, adds the atoms now sitting in each target column of that row to the running
    column counts used by :func:`btc_row_targets`.

    :param this_row: A QUA variable for the row just moved (int).
    :param nb_of_cols: A python variable for the number of columns in the array (int).
    :param occupancy_full: A 1D QUA vector for the tracked occupation matrix (int, row-major).
    :param band_columns: A 1D QUA vector with the indices of the target columns (int).
    :param band_counts: A 1D QUA vector with the running counts, updated in place (int).
    :param n_band: A python variable for the number of target columns (int).

    :return: None
    """
    k = declare(int)
    with for_(k, 0, k < n_band, k + 1):
        assign(band_counts[k], band_counts[k] + occupancy_full[this_row * nb_of_cols + band_columns[k]])


def get_current_column(
    this_col,
    nb_of_rows,
    nb_of_cols,
    current_location_full,
    target_location_full,
    row_frequencies,
):
    """
    NEW QUA macro. Column counterpart of ``get_current_row``: gets the current and target locations and the target
    (row) frequencies of the current column from the full 1D row-major vectors.

    :param this_col: A QUA variable for the current column (int).
    :param nb_of_rows: A python variable for the number of rows in the array (int).
    :param nb_of_cols: A python variable for the number of columns in the array (int).
    :param current_location_full: A 1D QUA vector for the tracked occupation matrix (int, row-major).
    :param target_location_full: A 1D QUA vector for the target occupation matrix (int, row-major).
    :param row_frequencies: A 1D QUA vector for the row frequencies (int).

    :return: Three QUA 1D vectors for the atom locations, target locations and target frequencies of the current column.
    """
    current_location = declare(int, size=nb_of_rows)
    target_location = declare(int, size=nb_of_rows)
    target_frequencies = declare(int, size=nb_of_rows)
    freq_count = declare(int)
    assign(freq_count, 0)
    row = declare(int)
    with for_(row, 0, row < nb_of_rows, row + 1):
        assign(current_location[row], current_location_full[row * nb_of_cols + this_col])
        assign(target_location[row], target_location_full[row * nb_of_cols + this_col])
        with if_(target_location[row] == 1):
            assign(target_frequencies[freq_count], row_frequencies[row])
            assign(freq_count, freq_count + 1)
    return current_location, target_location, target_frequencies


def update_line_occupancy(
    occupancy_full,
    this_line,
    axis,
    nb_of_cols,
    line_length,
    nb_of_tweezers_python,
    amplitudes,
    frequencies,
    detunings,
    line_frequencies,
):
    """
    NEW QUA macro. Applies one line move to the tracked occupation matrix. The collision-free macro returns, for each
    active tweezer, its start frequency and its detuning; the source and destination sites are recovered by looking these
    frequencies up in the line's frequency table (exact integer match). All sources are cleared before any destination is
    set, so a site that is both a source and a destination ends up occupied.

    :param occupancy_full: A 1D QUA vector for the tracked occupation matrix (int, row-major), updated in place.
    :param this_line: A QUA variable for the row or column that was moved (int).
    :param axis: A python string, "row" for a row move or "col" for a column move.
    :param nb_of_cols: A python variable for the number of columns in the array (int).
    :param line_length: A python variable for the number of sites in the line (int).
    :param nb_of_tweezers_python: A python variable for the number of moving tones (int).
    :param amplitudes: A 1D QUA vector with the tweezer amplitudes (fixed, 1.0 = active).
    :param frequencies: A 1D QUA vector with the tweezer start frequencies (int).
    :param detunings: A 1D QUA vector with the tweezer detunings (int).
    :param line_frequencies: A 1D QUA vector with the site frequencies along the line (int).

    :return: None
    """
    j = declare(int)
    site = declare(int)

    def _index(site_index):
        if axis == "row":
            return this_line * nb_of_cols + site_index
        return site_index * nb_of_cols + this_line

    with for_(j, 0, j < nb_of_tweezers_python, j + 1):
        with if_(amplitudes[j] > 0.5):
            with for_(site, 0, site < line_length, site + 1):
                with if_(line_frequencies[site] == frequencies[j]):
                    assign(occupancy_full[_index(site)], 0)
    with for_(j, 0, j < nb_of_tweezers_python, j + 1):
        with if_(amplitudes[j] > 0.5):
            with for_(site, 0, site < line_length, site + 1):
                with if_(line_frequencies[site] == frequencies[j] + detunings[j]):
                    assign(occupancy_full[_index(site)], 1)


def line_chirp_rates(nb_of_tweezers_python, detunings, aod_const_len, maximum_chirp_rate, piecewise_chirp, nb_of_segments):
    """
    Python-level helper (no new QUA operation): chains ``calculate_pulse_length`` with the piecewise or constant chirp
    macro exactly as 07 does inline, so row and column moves share the same code.

    :return: ``(chirp_pulse_duration_qua, chirp_rates_qua)``; ``chirp_rates_qua`` is a python list of 1D QUA vectors
        (piecewise) or a 1D QUA vector (constant). The pulse duration is returned in clock cycles.
    """
    chirp_pulse_duration_qua = calculate_pulse_length(detunings, aod_const_len, max_rate=maximum_chirp_rate)
    if piecewise_chirp:
        chirp_rates_qua = calculate_piecewise_chirp_rates(nb_of_tweezers_python, detunings, chirp_pulse_duration_qua, nb_of_segments)
    else:
        chirp_rates_qua = calculate_chirp_rates(nb_of_tweezers_python, detunings, chirp_pulse_duration_qua)
    # Convert the chirp pulse duration in clock cycles
    assign(chirp_pulse_duration_qua, chirp_pulse_duration_qua >> 2)
    return chirp_pulse_duration_qua, chirp_rates_qua


def play_line_move(
    static_element_name,
    moving_element_names,
    amplitudes,
    chirp_rates,
    chirp_pulse_duration,
    piecewise_chirp,
    maximum_chirp_rate,
    align_element_names,
):
    """
    NEW QUA macro. The ramp-up / chirp / ramp-down block of 07, parameterised by a static tone (which selects the line)
    and a list of moving tones (one per atom). Row move: static = row tone, moving = column tones. Column move:
    static = first column tone, moving = row tones.

    :param static_element_name: The QUA element that holds the line (played at full amplitude, no chirp).
    :param moving_element_names: A python list of the QUA elements of the moving tones.
    :param amplitudes: A 1D QUA vector with the moving-tone amplitudes (fixed).
    :param chirp_rates: The chirp rates from :func:`line_chirp_rates`.
    :param chirp_pulse_duration: A QUA variable for the chirp duration in clock cycles (int).
    :param piecewise_chirp: A python bool, piecewise (minimal-jerk) or constant chirp.
    :param maximum_chirp_rate: A python variable, None for the default pulse length (as in 07).
    :param align_element_names: A python list of elements aligned before the move.

    :return: None
    """
    # Align only the phase-specific active tones supplied by the caller.
    align(*align_element_names)
    # Wait to calculate as much as possible before playing the pulses to minimize gaps
    if maximum_chirp_rate is not None:
        wait(200)
    # ramp up power of occupied tweezers and line selector
    play("rampup", static_element_name)
    for index, element in enumerate(moving_element_names):
        play("rampup" * amp(amplitudes[index]), element)
    # chirp tweezers
    play("const", static_element_name)
    for index, element in enumerate(moving_element_names):
        if piecewise_chirp:
            play("const" * amp(amplitudes[index]), element, chirp=(chirp_rates[index], "mHz/nsec"))
        elif maximum_chirp_rate is None:
            play("const" * amp(amplitudes[index]), element, chirp=(chirp_rates[index], "mHz/nsec"))
        else:
            play(
                "const" * amp(amplitudes[index]),
                element,
                duration=chirp_pulse_duration,
                chirp=(chirp_rates[index], "mHz/nsec"),
            )
    # ramp down power of occupied tweezers and line selector
    play("rampdown", static_element_name)
    for index, element in enumerate(moving_element_names):
        play("rampdown" * amp(amplitudes[index]), element)


###############
# QUA program #
###############


def build_atom_sorting_btc(
    *,
    atom_location_list_1d,
    atom_target_1d_python,
    row_IFs,
    column_IFs,
    column_phases,
    row_phases,
    nb_of_rows,
    nb_of_cols,
    nb_of_col_tweezers,
    nb_of_row_tweezers,
    nb_of_segments,
    aod_const_len,
    maximum_chirp_rate,
    piecewise_chirp,
    analog_occupation_matrix,
    raw_adc_acquisition,
    single_run,
    simulation,
    col_element_names,
    row_element_names,
    detector_element_name,
    threshold,
    save_occupancy=True,
):
    """Build and return the BTC ``atom_sorting_btc`` QUA program.

    Same conventions as ``build_atom_sorting`` in 07: every input is explicit and
    element names are passed in, so the program addresses either the pack's own
    elements (standalone) or the platform's element keys.

    :param col_element_names: python list of the column tone element names; tone i is
        index i. Row moves use the first ``nb_of_col_tweezers``; column moves use
        ``col_element_names[0]`` as the static column selector.
    :param row_element_names: python list of the row tone element names.
        ``row_element_names[0]`` is the static row selector of row moves (07's
        ``row_element_name``); column moves use the first ``nb_of_row_tweezers``.
    :param column_phases: per-site phases for column tones (length ``nb_of_cols``).
    :param row_phases: per-site phases for row tones (length ``nb_of_rows``).
    :param save_occupancy: also stream the tracked occupancy after each phase.
    """
    band_columns, band_needed = btc_band(np.asarray(atom_target_1d_python).reshape((nb_of_rows, nb_of_cols)))
    n_band = len(band_columns)
    if n_band == 0:
        raise ValueError("the target occupation is empty")
    if max(band_needed) > nb_of_row_tweezers:
        raise ValueError(f"a target column needs {max(band_needed)} atoms but only {nb_of_row_tweezers} row tones are available")
    if len(col_element_names) < nb_of_col_tweezers or len(row_element_names) < nb_of_row_tweezers:
        raise ValueError("not enough element names for the requested number of tones")
    if len(column_phases) != nb_of_cols or len(row_phases) != nb_of_rows:
        raise ValueError("column_phases/row_phases must have one entry per site")

    row_selector = row_element_names[0]
    col_selector = col_element_names[0]
    moving_cols = list(col_element_names[:nb_of_col_tweezers])
    moving_rows = list(row_element_names[:nb_of_row_tweezers])
    # Align only elements that actively participate in each phase.  The inactive
    # member of every shared-core row/column pair does not need to join the align.
    # This keeps the synchronization set minimal without changing the core mapping.
    row_move_elements = list(dict.fromkeys([row_selector, *moving_cols]))
    col_move_elements = list(dict.fromkeys([col_selector, *moving_rows]))

    with program() as atom_sorting_btc:
        # Variables that need resetting
        received_full_array = declare(bool, value=False)  # Flag indicating the end of occupation matrix readout

        # Debug variables
        raw_adc = declare_stream(adc_trace=True)  # Raw ADC trace for spectrograms
        data_stream = declare_stream()  # (from, to) pairs of every line move
        count_stream = declare_stream()  # number of atoms moved per line
        occupation_stream = declare_stream()  # analog readout of the occupation matrix
        occupancy_stream = declare_stream()  # tracked occupancy after each phase
        infinite_run = declare(bool, value=True)  # Flag used to perform the sorting only once instead of infinite_loop_()

        # QUA variables for the current row / column and the loop over sites
        current_row = declare(int)
        current_band = declare(int)
        current_col = declare(int)
        site = declare(int)
        # Tracked occupation matrix (updated after every line move) and its initial value
        occupancy_qua = declare(int, size=nb_of_rows * nb_of_cols)
        atom_initial_qua = declare(int, value=[int(x) for x in atom_location_list_1d])
        # Target occupation matrix and target columns
        atom_target_full_qua = declare(int, value=[int(x) for x in atom_target_1d_python])
        band_columns_qua = declare(int, value=band_columns)
        band_needed_qua = declare(int, value=band_needed)
        band_counts_qua = declare(int, size=n_band)
        # Row / column frequencies and per-site phases
        row_frequencies_qua = declare(int, value=[int(x) for x in row_IFs])
        column_frequencies_qua = declare(int, value=[int(x) for x in column_IFs])
        column_phases_qua = declare(fixed, value=[float(x) for x in column_phases])
        row_phases_qua = declare(fixed, value=[float(x) for x in row_phases])

        with while_(infinite_run):
            # Reset variables for new loop
            assign(received_full_array, False)
            with for_(site, 0, site < n_band, site + 1):
                assign(band_counts_qua[site], 0)

            ###############################################
            # Measure occupation matrix from analog input #
            ###############################################
            if analog_occupation_matrix:
                measured_occupation_qua, received_full_array = analog_readout(
                    nb_of_rows, nb_of_cols, threshold, received_full_array, occupation_stream
                )
                with for_(site, 0, site < nb_of_rows * nb_of_cols, site + 1):
                    assign(occupancy_qua[site], measured_occupation_qua[site])
            else:
                with for_(site, 0, site < nb_of_rows * nb_of_cols, site + 1):
                    assign(occupancy_qua[site], atom_initial_qua[site])
                assign(received_full_array, True)

            with if_(received_full_array):
                ##################################
                # Phase 1: row balancing (rows)  #
                ##################################
                with for_(current_row, 0, current_row < nb_of_rows, current_row + 1):
                    # Target of this row: the target columns that are still short of atoms
                    atom_location_qua, atom_target_qua, target_frequencies_qua = btc_row_targets(
                        current_row,
                        nb_of_cols,
                        occupancy_qua,
                        band_columns_qua,
                        band_needed_qua,
                        band_counts_qua,
                        n_band,
                        nb_of_col_tweezers,
                        column_frequencies_qua,
                    )
                    # Derive number of required tweezers
                    number_of_tweezers = find_number_of_tweezers(atom_location_qua, atom_target_qua, nb_of_col_tweezers)
                    # Collision-free assignment (unchanged macro from array_sorting_macros)
                    amplitude_qua, frequency_qua, phase_qua, detuning_qua = assign_tweezers_to_atoms_collision_free(
                        number_of_tweezers,
                        nb_of_col_tweezers,
                        atom_location_qua,
                        column_frequencies_qua,
                        target_frequencies_qua,
                        column_phases_qua,
                        atom_target_qua,
                        nb_of_cols,
                        data_stream,
                        count_stream,
                    )
                    chirp_pulse_duration_qua, chirp_rates_qua = line_chirp_rates(
                        nb_of_col_tweezers, detuning_qua, aod_const_len, maximum_chirp_rate, piecewise_chirp, nb_of_segments
                    )
                    # Row selector on this row, column tones on the atoms
                    set_tweezers_frequencies_and_phases(
                        nb_of_col_tweezers,
                        frequency_qua,
                        row_frequencies_qua[current_row],
                        phase_qua,
                        row_selector,
                        moving_cols,
                    )
                    play_line_move(
                        row_selector,
                        moving_cols,
                        amplitude_qua,
                        chirp_rates_qua,
                        chirp_pulse_duration_qua,
                        piecewise_chirp,
                        maximum_chirp_rate,
                        row_move_elements,
                    )
                    # Measure raw adc trace for spectrograms
                    if raw_adc_acquisition and not simulation:
                        measure("readout", detector_element_name, adc_stream=raw_adc)
                    # Track the move and update the running column counts
                    update_line_occupancy(
                        occupancy_qua,
                        current_row,
                        "row",
                        nb_of_cols,
                        nb_of_cols,
                        nb_of_col_tweezers,
                        amplitude_qua,
                        frequency_qua,
                        detuning_qua,
                        column_frequencies_qua,
                    )
                    add_row_to_band_counts(current_row, nb_of_cols, occupancy_qua, band_columns_qua, band_counts_qua, n_band)

                if save_occupancy:
                    with for_(site, 0, site < nb_of_rows * nb_of_cols, site + 1):
                        save(occupancy_qua[site], occupancy_stream)

                ########################################
                # Phase 2: column compression (cols)   #
                ########################################
                with for_(current_band, 0, current_band < n_band, current_band + 1):
                    assign(current_col, band_columns_qua[current_band])
                    atom_location_col_qua, atom_target_col_qua, target_frequencies_col_qua = get_current_column(
                        current_col,
                        nb_of_rows,
                        nb_of_cols,
                        occupancy_qua,
                        atom_target_full_qua,
                        row_frequencies_qua,
                    )
                    number_of_col_tweezers = find_number_of_tweezers(
                        atom_location_col_qua, atom_target_col_qua, nb_of_row_tweezers
                    )
                    amplitude_col_qua, frequency_col_qua, phase_col_qua, detuning_col_qua = (
                        assign_tweezers_to_atoms_collision_free(
                            number_of_col_tweezers,
                            nb_of_row_tweezers,
                            atom_location_col_qua,
                            row_frequencies_qua,
                            target_frequencies_col_qua,
                            row_phases_qua,
                            atom_target_col_qua,
                            nb_of_rows,
                            data_stream,
                            count_stream,
                        )
                    )
                    chirp_pulse_duration_col_qua, chirp_rates_col_qua = line_chirp_rates(
                        nb_of_row_tweezers, detuning_col_qua, aod_const_len, maximum_chirp_rate, piecewise_chirp, nb_of_segments
                    )
                    # Roles swap: first column tone selects the column, row tones move the atoms
                    set_tweezers_frequencies_and_phases(
                        nb_of_row_tweezers,
                        frequency_col_qua,
                        column_frequencies_qua[current_col],
                        phase_col_qua,
                        col_selector,
                        moving_rows,
                    )
                    play_line_move(
                        col_selector,
                        moving_rows,
                        amplitude_col_qua,
                        chirp_rates_col_qua,
                        chirp_pulse_duration_col_qua,
                        piecewise_chirp,
                        maximum_chirp_rate,
                        col_move_elements,
                    )
                    if raw_adc_acquisition and not simulation:
                        measure("readout", detector_element_name, adc_stream=raw_adc)
                    update_line_occupancy(
                        occupancy_qua,
                        current_col,
                        "col",
                        nb_of_cols,
                        nb_of_rows,
                        nb_of_row_tweezers,
                        amplitude_col_qua,
                        frequency_col_qua,
                        detuning_col_qua,
                        row_frequencies_qua,
                    )

                if save_occupancy:
                    with for_(site, 0, site < nb_of_rows * nb_of_cols, site + 1):
                        save(occupancy_qua[site], occupancy_stream)
                # Exit the infinite loop in case just a single sorting sequence is needed
                if single_run:
                    assign(infinite_run, False)

        with stream_processing():
            data_stream.save_all("data")
            count_stream.save_all("count")
            if save_occupancy:
                occupancy_stream.save_all("occupancy")
            if analog_occupation_matrix:
                occupation_stream.save_all("occupation")
            if raw_adc_acquisition and not simulation:
                if LF_RO[1] == 1:
                    raw_adc.input1().save_all("raw_data")
                else:
                    raw_adc.input2().save_all("raw_data")

    return atom_sorting_btc


###################
# Post-processing #
###################


def btc_line_arrays(plan_or_occupations, atom_initial_occupation, atom_target_occupation, column_IFs, row_IFs):
    """Per-line data (occupation, target frequencies, frequency axis) for the spectrogram of every line move."""
    band_columns = plan_or_occupations["band_columns"]
    intermediate = np.asarray(plan_or_occupations["atom_intermediate_occupation"])
    phase1_targets = np.asarray(plan_or_occupations["phase1_row_targets"])
    target = np.asarray(atom_target_occupation)
    line_occupation, line_targets, line_IFs, line_titles = [], [], [], []
    for row, occ_row in enumerate(np.asarray(atom_initial_occupation)):
        line_occupation.append(list(occ_row))
        line_targets.append([int(column_IFs[c]) for c in np.flatnonzero(phase1_targets[row])])
        line_IFs.append(np.asarray(column_IFs))
        line_titles.append(f"Phase 1 - row {row + 1}")
    for col in band_columns:
        line_occupation.append(list(intermediate[:, col]))
        line_targets.append([int(row_IFs[r]) for r in np.flatnonzero(target[:, col])])
        line_IFs.append(np.asarray(row_IFs))
        line_titles.append(f"Phase 2 - column {col + 1}")
    return line_occupation, line_targets, line_IFs, line_titles


def plot_btc_results(
    raw,
    *,
    plan,
    column_IFs,
    row_IFs,
    atom_initial_occupation,
    atom_target_occupation,
    atom_final_occupation,
    fs=14,
    subplot_ncols=4,
    specgram_nfft=2**13,
    specgram_Fs=1e9,
    specgram_noverlap=100,
    specgram_mode="magnitude",
):
    """NEW. One figure: initial / after phase 1 / target / current occupation matrices, then one spectrogram per line move."""
    line_occupation, line_targets, line_IFs, line_titles = btc_line_arrays(
        plan, atom_initial_occupation, atom_target_occupation, column_IFs, row_IFs
    )
    n_lines = len(line_titles) if raw is not None else 0
    n_occ = 4
    subplot_nrows = -(-(n_occ + n_lines) // subplot_ncols)
    fig, axes = plt.subplots(subplot_nrows, subplot_ncols, figsize=(25, 6 * subplot_nrows))
    axes = np.atleast_1d(axes).ravel()
    matrices = [
        ("Initial", np.asarray(atom_initial_occupation)),
        ("After phase 1", np.asarray(plan["atom_intermediate_occupation"])),
        ("Target", np.asarray(atom_target_occupation)),
        ("Current", atom_occupation_matrix(
            "current",
            atom_initial_occupation=atom_initial_occupation,
            atom_target_occupation=atom_target_occupation,
            atom_final_occupation=np.minimum(np.asarray(atom_final_occupation), 1),
        )),
    ]
    for ax, (title, mat) in zip(axes[:n_occ], matrices):
        plot_atom_occupation_matrix(mat, ax=ax, title=title, fs=fs)
    for i in range(n_lines):
        ax = axes[n_occ + i]
        spacing = float(line_IFs[i][1] - line_IFs[i][0])
        plot_atom_sorting_spectrogram_row(
            i,
            raw,
            column_IFs=line_IFs[i],
            column_spacing=spacing,
            atom_initial_occupation=line_occupation,
            target_frequencies_full_python=line_targets,
            ax=ax,
            fs=fs,
            specgram_nfft=specgram_nfft,
            specgram_Fs=specgram_Fs,
            specgram_noverlap=specgram_noverlap,
            specgram_mode=specgram_mode,
        )
        ax.set_title(line_titles[i], fontsize=fs)
    for ax in axes[n_occ + n_lines :]:
        ax.set_visible(False)
    fig.tight_layout()
    return fig


def save_btc_plot_data(path, raw, *, plan, column_IFs, row_IFs, atom_initial_occupation, atom_target_occupation, atom_final_occupation):
    """NEW. Save everything needed to reproduce the BTC figure (same spirit as ``save_atom_sorting_plot_data``)."""
    np.savez_compressed(
        path,
        raw_data=np.asarray(raw if raw is not None else [], dtype=object),
        column_IFs=np.asarray(column_IFs),
        row_IFs=np.asarray(row_IFs),
        atom_initial_occupation=np.asarray(atom_initial_occupation),
        atom_target_occupation=np.asarray(atom_target_occupation),
        atom_intermediate_occupation=np.asarray(plan["atom_intermediate_occupation"]),
        atom_final_occupation=np.asarray(atom_final_occupation),
        phase1_row_targets=np.asarray(plan["phase1_row_targets"]),
        band_columns=np.asarray(plan["band_columns"]),
    )
    print(f"Saved plot data to {path}")


############################################
# Common platform-facing sorter contract   #
############################################


def build_platform_program(
    cfg,
    *,
    col_element_names,
    row_element_names,
    detector_element_name,
    seed=None,
    atom_target_occupation=None,
    atom_initial_occupation=None,
    raw_adc_acquisition=False,
    nb_of_segments=10,
):
    """Build BTC through the common platform-facing sorter contract.

    The signature matches 07's adapter. Algorithm selection is therefore only the
    ``_BUILDER_FILE`` value in :mod:`platform_operations`; no BTC-specific public
    operation or platform-layout switch is required.
    """
    if not col_element_names or not row_element_names:
        raise ValueError("BTC requires at least one column and one row element")
    nb_of_rows, nb_of_cols = cfg.nb_of_rows, cfg.nb_of_cols
    nb_of_col_tweezers = min(cfg.total_number_of_tweezers, len(col_element_names))
    nb_of_row_tweezers = len(row_element_names)
    column_IFs, row_IFs = cfg.column_IFs[:nb_of_cols], cfg.row_IFs[:nb_of_rows]

    rng = np.random.default_rng(seed)
    if atom_target_occupation is None:
        n_border = (nb_of_cols - nb_of_col_tweezers) // 2
        atom_target_occupation = np.zeros((nb_of_rows, nb_of_cols), dtype=int)
        atom_target_occupation[n_border : nb_of_rows - n_border, n_border : nb_of_cols - n_border] = 1
    atom_target_occupation = np.asarray(atom_target_occupation, dtype=int)
    if atom_target_occupation.shape != (nb_of_rows, nb_of_cols):
        raise ValueError(
            "atom_target_occupation must have shape "
            f"{(nb_of_rows, nb_of_cols)}, got {atom_target_occupation.shape}"
        )
    if atom_initial_occupation is None:
        atom_initial_occupation = (rng.random((nb_of_rows, nb_of_cols)) < 0.6).astype(int).tolist()
    else:
        atom_initial_occupation = np.asarray(atom_initial_occupation, dtype=int).tolist()
    if np.asarray(atom_initial_occupation).shape != (nb_of_rows, nb_of_cols):
        raise ValueError(
            "atom_initial_occupation must have shape "
            f"{(nb_of_rows, nb_of_cols)}, got {np.asarray(atom_initial_occupation).shape}"
        )
    band_columns, band_needed = btc_band(atom_target_occupation)
    if not band_columns:
        raise ValueError("atom_target_occupation is empty")
    if max(band_needed) > nb_of_row_tweezers:
        raise RuntimeError(
            f"BTC column moves need {max(band_needed)} row tones but the platform declares "
            f"{nb_of_row_tweezers} row_selector_* channels. Add row_selector_02..NN to naa/platform.py "
            "and their tone configs to naa/parameters.json."
        )
    column_phases = rng.uniform(0, 1, size=nb_of_cols)
    row_phases = rng.uniform(0, 1, size=nb_of_rows)
    plan = plan_btc_python(atom_initial_occupation, atom_target_occupation, nb_of_col_tweezers, nb_of_row_tweezers)

    program = build_atom_sorting_btc(
        atom_location_list_1d=[j for sub in atom_initial_occupation for j in sub],
        atom_target_1d_python=[int(j) for sub in atom_target_occupation for j in sub],
        row_IFs=row_IFs,
        column_IFs=column_IFs,
        column_phases=column_phases,
        row_phases=row_phases,
        nb_of_rows=nb_of_rows,
        nb_of_cols=nb_of_cols,
        nb_of_col_tweezers=nb_of_col_tweezers,
        nb_of_row_tweezers=nb_of_row_tweezers,
        nb_of_segments=nb_of_segments,
        aod_const_len=cfg.aod_const_len,
        maximum_chirp_rate=None,
        piecewise_chirp=True,
        analog_occupation_matrix=False,
        raw_adc_acquisition=raw_adc_acquisition,
        single_run=True,
        simulation=False,
        col_element_names=col_element_names,
        row_element_names=row_element_names,
        detector_element_name=detector_element_name,
        threshold=cfg.threshold,
    )
    context = {
        "sorter": "btc",
        "atom_initial_occupation": atom_initial_occupation,
        "atom_target_occupation": atom_target_occupation,
        "band_columns": band_columns,
        "column_IFs": column_IFs,
        "row_IFs": row_IFs,
        "plan": plan,
        "raw_adc_acquisition": raw_adc_acquisition,
    }
    return program, context


def reconstruct_platform_result(*, data, count, context):
    """Reconstruct BTC results through the common platform-facing contract."""
    intermediate, final = reconstruct_btc_occupation(
        data,
        count,
        context["atom_initial_occupation"],
        context["band_columns"],
    )
    return {
        "atom_final_occupation": np.asarray(final, dtype=int),
        "atom_intermediate_occupation": np.asarray(intermediate, dtype=int),
    }


if __name__ == "__main__":
    #####################################################################
    # Configuration start

    #############################
    # Define run configurations #
    #############################
    # Enables the piecewise chirp decomposition for minimal jerk trajectory
    piecewise_chirp = True
    # Reads the current occupation matrix via analog readout
    analog_occupation_matrix = False
    # Acquires chirp tones to plot spectrograms - output should be connected to OPX analog input
    raw_adc_acquisition = True
    # Runs the sorting only once, else is infinite loop
    single_run = True
    # Maximum constant chirp rate in Hz/ns, None uses default pulse length from config
    maximum_chirp_rate = None
    # Run simulation instead of real execution
    simulation = False
    # Build the program and write the QUA script to Data/ without connecting to the QOP
    dry_run = True

    # already defined in configuration.py
    # nb_of_rows = 20
    # nb_of_cols = 20
    # total_number_of_tweezers = 14
    nb_of_segments = 10
    nb_of_col_tweezers = total_number_of_tweezers
    nb_of_row_tweezers = total_number_of_tweezers  # row tones for column moves (row_AOD + row_AOD_2..N)
    _column_IFs = column_IFs[:nb_of_cols]
    _row_IFs = row_IFs[:nb_of_rows]

    ############################
    # Target occupation matrix #
    ############################
    # Centered pattern (same as 07)
    n_border = (nb_of_cols - total_number_of_tweezers) // 2
    atom_target_occupation = np.ones((nb_of_rows, nb_of_cols), dtype=int)
    atom_target_occupation[:n_border, :] = 0  # top border
    atom_target_occupation[-n_border:, :] = 0  # bottom border
    atom_target_occupation[:, :n_border] = 0  # left border
    atom_target_occupation[:, -n_border:] = 0  # right border

    # Configuration end
    #####################################################################

    ################
    # Verification #
    ################
    if maximum_chirp_rate is not None and piecewise_chirp:
        raise NotImplementedError("Dynamic pulse duration with piecewise chirps is not implemented.")
    if not analog_occupation_matrix:
        # Initial occupation matrix in 2D
        atom_initial_occupation = [
            list(map(int, np.random.choice([0, 1], size=nb_of_cols, p=[0.4, 0.6]))) for i in range(nb_of_rows)
        ]
    else:
        raise NotImplementedError("Analog occupation matrix: the Python plan needs the occupation on the host.")
    atom_location_list_1d = [j for sub in atom_initial_occupation for j in sub]
    atom_target_1d_python = [int(j) for sub in atom_target_occupation for j in sub]

    # Python mirror of what the QUA program will do
    plan = plan_btc_python(atom_initial_occupation, atom_target_occupation, nb_of_col_tweezers, nb_of_row_tweezers)
    print("Initial occupation matrix:")
    print_2d(atom_initial_occupation)
    print("Atom target matrix:")
    print_2d(atom_target_occupation)
    print("Expected occupation after phase 1 (row balancing):")
    print_2d(plan["atom_intermediate_occupation"])
    print("Expected final occupation matrix:")
    print_2d(plan["atom_final_occupation"])
    print(f"Enough atoms (sum_r min(k_r, w) >= target size): {plan['sufficient_atoms']}; expected defect-free: {plan['success']}")

    # Element names for the standalone run: the pack's own QUA elements plus the new row tones.
    col_element_names = [f"col_AOD_{i + 1}" for i in range(total_number_of_tweezers)]
    row_element_names = ["row_AOD"] + [f"row_AOD_{k}" for k in range(2, nb_of_row_tweezers + 1)]
    detector_element_name = "detector"
    config_btc = add_btc_row_tone_elements(config, nb_of_row_tweezers)

    # Per-site phases (see adaptation 3 in the module docstring)
    column_phases = np.random.uniform(0, 1, size=nb_of_cols)
    row_phases = np.random.uniform(0, 1, size=nb_of_rows)

    atom_sorting_btc = build_atom_sorting_btc(
        atom_location_list_1d=atom_location_list_1d,
        atom_target_1d_python=atom_target_1d_python,
        row_IFs=_row_IFs,
        column_IFs=_column_IFs,
        column_phases=column_phases,
        row_phases=row_phases,
        nb_of_rows=nb_of_rows,
        nb_of_cols=nb_of_cols,
        nb_of_col_tweezers=nb_of_col_tweezers,
        nb_of_row_tweezers=nb_of_row_tweezers,
        nb_of_segments=nb_of_segments,
        aod_const_len=aod_const_len,
        maximum_chirp_rate=maximum_chirp_rate,
        piecewise_chirp=piecewise_chirp,
        analog_occupation_matrix=analog_occupation_matrix,
        raw_adc_acquisition=raw_adc_acquisition,
        single_run=single_run,
        simulation=simulation,
        col_element_names=col_element_names,
        row_element_names=row_element_names,
        detector_element_name=detector_element_name,
        threshold=threshold,
    )

    if dry_run:
        script_path = save_dir / "atom_btc_sorting_program.py"
        script_path.write_text(generate_qua_script(atom_sorting_btc, config_btc))
        print(f"Dry run: QUA script written to {script_path}")
    else:
        #####################################
        #  Open Communication with the QOP  #
        #####################################
        qmm = QuantumMachinesManager(host=qop_ip, cluster_name=cluster_name, timeout=1000)

        if not simulation:
            qm = qmm.open_qm(config_btc, close_other_machines=True)
            job = qm.execute(atom_sorting_btc)
            res = job.result_handles
            res.wait_for_all_values()

            moves = res.get("data").fetch_all()["value"]
            tot_atom_moved_list = res.get("count").fetch_all()["value"]
            occupancy = res.get("occupancy").fetch_all()["value"]
            atom_intermediate_occupation, atom_final_occupation = reconstruct_btc_occupation(
                moves, tot_atom_moved_list, atom_initial_occupation, plan["band_columns"]
            )
            print("Final occupation matrix:")
            print_2d(atom_final_occupation)
            print("Run vs Python plan:", compare_btc_run_with_plan(moves, tot_atom_moved_list, plan, atom_initial_occupation, occupancy))

            raw = res.get("raw_data").fetch_all()["value"] if raw_adc_acquisition else None
            plot_kwargs = dict(
                plan=plan,
                column_IFs=_column_IFs,
                row_IFs=_row_IFs,
                atom_initial_occupation=atom_initial_occupation,
                atom_target_occupation=atom_target_occupation,
                atom_final_occupation=atom_final_occupation,
            )
            save_btc_plot_data(BTC_PLOT_DATA_FILE, raw, **plot_kwargs)
            plot_btc_results(raw, **plot_kwargs)
            plt.show()
        else:
            n_moves = nb_of_rows + len(plan["band_columns"])
            simulation_duration = min((n_moves + 1) * readout_len + 500 * u.us, 10 * u.ms) // 4  # in clock cycles = 4ns
            job = qmm.simulate(config_btc, atom_sorting_btc, SimulationConfig(simulation_duration))
            samples = job.get_simulated_samples()
            waveform_report = job.get_simulated_waveform_report()
            waveform_report.create_plot(samples, plot=True)
    print("Done")

# %%
