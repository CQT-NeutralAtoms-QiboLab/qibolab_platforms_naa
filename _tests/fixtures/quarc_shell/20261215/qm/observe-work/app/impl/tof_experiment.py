
from pathlib import Path
import yaml
from configuration import *
from typing import Any
from types import SimpleNamespace
import quarc
from generated.qua.modules.tof_experiment import TofExperiment as TofExperimentBase
from qm.qua import align, assign, declare, declare_stream, for_, frame_rotation_2pi, if_, play, save, stream_processing, wait, while_, wait_for_trigger
from qm.qua import Cast, fixed, ramp_to_zero, update_frequency
from qm.qua import Math, else_
from qm_runtime.qua.debug import INFO, qm_debug
from quarc_observe.packets import MAX_CHUNK_ACTIONS
from qua_macros.array_sorting_macros import assign_tweezers_to_atoms, find_number_of_tweezers, get_current_row
from qua_macros.array_sorting_macros import get_current_row_aod
from configuration import (NUM_X_TWEEZERS, all_tweezer_elements, number_of_segments, segment_length,
                           x_tweezer_elements, x_tweezer_phases, y_tweezer_elements, y_tweezer_phases)

from qua_macros.minimal_jerk import play_minimal_jerk_chirp
from amplitude_calibration import load_xy_amp_calibration

from qua_macros.long_wait import long_wait

PARAMS_YAML_PATH = Path("experiments/tof_tweezer/tof_tweezer_sequence.yaml")
CQT_NAA_ROOT = Path("/home/opxinterfacepc/Desktop/cqt-naa") 
SEQUENCE_PATH = Path("controller/ARTIQ/repository/scripts/tof_tweezer_sequence.py")

class TofExperiment(TofExperimentBase):
    ATOM_TARGET_LOCATION = None
    TWEEZER_COLUMN_LOCATION = None
    TWEEZER_ROW_LOCATION = None

    num_shots = yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["scan"]["num_shots"]
    # Sorting rounds per shot = images per shot - 1 (ARTIQ triggers the OPX after every image but the last).
    SORT_ROUNDS = len(yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["scan"]["tof_list"]) - 1
    artiq_sequence_time = (
        float(yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["trigger"]["post_trigger_delay"])
        + float(yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["trigger"]["qm_trigger_width"])
        + yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["mot_loading"]["mot_load"]
        + yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["pgc"]["pgc_time"]
        + yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["tweezer"]["tweezer_load"]
    )
    # Calibration runs set these from the host script: a longer gap so each frame's
    # pixels can be pulled before the next shot overwrites it, and no sort.
    SHOT_GAP_CYCLES = int(200e6 / 4)   # 200 ms between shots (normal runs)
    DO_SORT = True
    # Y pass (sort_columns_y) before the row pass: fills the target lines from the other lines.
    DO_Y_PASS = True
    # Row pass that leaves every leftover outside the target block (sort_rows_windowed), then throw
    # every atom not on a target off the array (eject_surplus). False -> the original sort_rows().
    DO_EJECT = False
    # Round 2+ only (sort_rounds): off the new image, spare atoms of full target columns go sideways
    # to columns with holes (sort_columns_rebalance, before the Y-pass), and spares of full target
    # lines go up/down to lines with holes (sort_rows_rebalance, before the row-pass). Without this a
    # full column's / line's extra atoms are never used. False -> exactly the original sort.
    DO_REBALANCE = True
    # Skip the sort of a shot whose FIRST image has fewer atoms than this (the shot still runs:
    # ARTIQ's timing is fixed, so every image is still read out, just no moves). None = the number
    # of target sites (not enough atoms to fill the target); 0 = never skip.
    MIN_LOADED_ATOMS = None
    # Round 2+: row pass -> rebalance -> row pass (instead of rebalance -> row pass). The first row pass moves
    # the short lines' own spares into the target, which frees their sites in the spare columns for the
    # rebalance to drop atoms on. Needs DO_REBALANCE, LANE_SORT and DO_EJECT = False; else the old order.
    ROW_PASS_BEFORE_REBALANCE = False

    # Most atoms one rebalance batch moves per line/column. Every possible move is a separate chirp
    # copied into the QUA program, so 7 (all tones) made the program too big to compile in 120 s.
    REBALANCE_MAX_MOVES = 10
    # Y tones of sort_rows_rebalance (spare columns: atoms up/down into lines short of atoms). Its bookkeeping
    # is in QUA loops and its X tone is a plain hold, so only these Y chirps grow the program.
    RB_Y_TONES = 5
    # Row pass batches per line, one image (sort_rows_multipass): each batch moves up to X_TWEEZERS atoms,
    # then the next batch fills the following targets, assuming the previous batch worked. 1 = sort_rows().
    # ROW_PASSES = 2   # with 10 tones the 2-batch program did not compile in 10 min
    ROW_PASSES = 1
    # True: sort_rows_lane (atoms on a target stay put; spares travel half a row aside, between the rows, to the
    # holes). False: the original sort_rows.
    LANE_SORT = True
    LANE_SHIFT_TIME_US = 50   # time of each half-row Y shift (aside, and back); the X move keeps chirp_pulse_length
    # X tone phases, set once at the start: "optimised" = searched for the first X_TWEEZERS target columns
    # (cached in data_local/optimised_phases.json, as aod_slm_transfer_test), "newman" = the old default.
    X_PHASES = "optimised"
    EJECT_SITES = 2   # ejected atoms are released at least this many column spacings past the array edge
    # Simple sort (sort_one_row): only row SORT_ROW, and only these moves, (from column, to column).
    # Each move uses its own X tone (needs X_TWEEZERS >= len(MOVES) in OPX_CQT.py).
    SORT_ROW = 7
    MOVES = [(1, 1)]
    # Measured on camera 22 Oct: the X tones step through the classifier's ROWS and the Y tone picks a
    # classifier COLUMN (X/Y transposed), and X lands +0.4 site too far (~+0.27 MHz). So the move check
    # reads site (row = X index, column = SORT_ROW) and the X tones are shifted by X_FREQ_OFFSET.
    TRANSPOSED = True
    X_FREQ_OFFSET = 0#-270_000   # Hz
    Y_FREQ_OFFSET = 0#-170_000   # Hz: Y landed ~0.25 site short (column 4.75); +170 kHz gave 4.51, so negative

    def config(self):
        from configuration import config
        return config 

    def declarations(self):
        self.n = declare(int)
        self.num_actions = declare(int)
        self.plan = self.build_sort_plan()
        self.x_amp_calibration, self.y_amp_calibration = self.load_amp_calibration()
        self.remaining = declare(int)
        self.pulled = declare(int)
        self.i = declare(int)
        self.atom_location_full_qua = declare(int, value=[1] * self.plan.array_len)
        self.atom_location_stream = declare_stream()
        self.current_row = declare(int)
        self.atom_target_full_qua = declare(int, value=self.plan.atom_target_1d)
        self.target_frequencies_full_qua = declare(int, value=self.plan.target_frequencies_1d)
        self.row_frequencies_qua = declare(int, value=self.plan.row_IFs)
        self.column_frequencies_qua = declare(int, value=self.plan.column_IFs)
        assert len(self.MOVES) <= len(x_tweezer_elements), (
            f"{len(self.MOVES)} moves need X_TWEEZERS >= {len(self.MOVES)} in OPX_CQT.py (one X tone per move)")
        # sort_one_row: per move, start frequency, detuning to the target, and "do this move" flag.
        self.move_f0 = [declare(int, value=self.plan.column_IFs[src] + self.X_FREQ_OFFSET) for src, dst in self.MOVES]
        self.move_df = [declare(int, value=self.plan.column_IFs[dst] - self.plan.column_IFs[src]) for src, dst in self.MOVES]
        self.do_move = [declare(bool) for _ in self.MOVES]
        self.any_move = declare(bool)
        # sort_one_row's 01 case: the reverse move, destination -> source.
        self.move_back_f0 = [declare(int, value=self.plan.column_IFs[dst] + self.X_FREQ_OFFSET) for src, dst in self.MOVES]
        self.move_back_df = [declare(int, value=self.plan.column_IFs[src] - self.plan.column_IFs[dst]) for src, dst in self.MOVES]
        self.do_move_back = [declare(bool) for _ in self.MOVES]
        self.y_f0 = declare(int, value=self.plan.row_IFs[self.SORT_ROW] + self.Y_FREQ_OFFSET)
        # sort_one_row_held: minimal-jerk frequency for every segment, precomputed (forward and back),
        # plus one loop index per move so both moves run on their own threads.
        f_src = [self.plan.column_IFs[src] + self.X_FREQ_OFFSET for src, dst in self.MOVES]
        f_dst = [self.plan.column_IFs[dst] + self.X_FREQ_OFFSET for src, dst in self.MOVES]
        self.move_path = [declare(int, value=self.minimal_jerk_path(a, b)) for a, b in zip(f_src, f_dst)]
        self.move_back_path = [declare(int, value=self.minimal_jerk_path(b, a)) for a, b in zip(f_src, f_dst)]
        self.move_i = [declare(int) for _ in self.MOVES]
        # sort_columns_y: per X column, the atom lines, the chosen window and the moves.
        n = self.plan.nb_of_rows
        self.round = declare(int)                     # sort_rounds: current round
        self.skip_shot = declare(bool, value=False)   # image 1 had < MIN_LOADED_ATOMS atoms: no sort this shot
        self.yp_c = declare(int)                      # X column being sorted
        self.yp_r = declare(int)                      # loop index over Y lines
        self.yp_j = declare(int)                      # loop index inside a window
        self.yp_s = declare(int)                      # candidate offset / window start
        self.yp_m = declare(int)                      # atoms in this column
        self.yp_k = declare(int)                      # moves in this column (one Y tone each)
        self.yp_base = declare(int)                   # first moved atom, index into yp_lines
        self.yp_off = declare(int)                    # first target line used = target block start + yp_off
        self.yp_cost = declare(int)
        self.yp_best = declare(int)
        self.yp_valid = declare(bool)
        self.yp_any = declare(bool)                   # does any atom actually change line?
        self.yp_lines = declare(int, size=n)          # Y lines holding an atom, ascending
        self.yp_src = declare(int, size=len(y_tweezer_elements))
        self.yp_dst = declare(int, size=len(y_tweezer_elements))
        # sort_rows_windowed / eject_surplus: the same bookkeeping along X, one AOD line at a time.
        self.rp_r = declare(int)                      # AOD line being sorted
        self.rp_c = declare(int)                      # loop index over X columns
        self.rp_j = declare(int)
        self.rp_s = declare(int)
        self.rp_m = declare(int)
        self.rp_k = declare(int)
        self.rp_base = declare(int)
        self.rp_off = declare(int)
        self.rp_cost = declare(int)
        self.rp_best = declare(int)
        self.rp_valid = declare(bool)
        self.rp_any = declare(bool)
        self.rp_cols = declare(int, size=n)           # X columns holding an atom, ascending
        self.rp_src = declare(int, size=len(x_tweezer_elements))
        self.rp_dst = declare(int, size=len(x_tweezer_elements))
        # sort_rows_multipass: target columns of every AOD line (padded to n per line), their count per line,
        # and per batch: atoms in place (prefix), atoms/targets used, and which tones move.
        # Only declared when used: unused arrays (mp_tgt is n*n) still go into the program the OPX compiles.
        if self.ROW_PASSES > 1:
            tgt_cols = [[c for c in range(n) if self.plan.atom_target_list[r][c]] for r in range(n)]
            self.mp_tgt = declare(int, value=[c for cols in tgt_cols for c in cols + [0] * (n - len(cols))])
            self.mp_nt = declare(int, value=[len(cols) for cols in tgt_cols])
            self.mp_cols = declare(int, size=n + 1)       # +1: the prefix loop reads one past the last atom
            self.mp_pass = declare(int)
            self.mp_t = declare(int)                      # tones used in this batch
            self.mp_lim = declare(int)                    # right-movers must land left of this column
            self.mp_N = declare(int)
            self.mp_go = declare(bool, size=len(x_tweezer_elements))
            self.mp_f0 = declare(int, size=len(x_tweezer_elements))   # Hz: start frequency per tone
            self.mp_df = declare(int, size=len(x_tweezer_elements))   # Hz: detuning to the target per tone
            self.mp_site = declare(int)                   # classifier site being updated
            self.mp_base = declare(int)                   # line * n: start of this line in mp_tgt
            self.mp_a = declare(int)                      # atom column j
            self.mp_b = declare(int)                      # target column j
            self.mp_ok = declare(bool)
        self.ej_n = declare(int)                      # atoms picked for this eject round
        self.ej_lo = declare(int)                     # surplus = columns < ej_lo or > ej_hi on this line
        self.ej_hi = declare(int)
        self.ej_col = declare(int)
        self.ej_c = declare(int, size=len(x_tweezer_elements))
        self.ej_pass = declare(int)                   # 0, 1 = left side (2 rounds); 2, 3 = right side
        self.ej_left = declare(bool)
        self.ej_in = declare(bool)
        self.ej_edge = declare(int)                   # Hz: outermost column frequency on this side
        self.ej_sign = declare(int)                   # -1 left, +1 right
        # sort_columns_rebalance: per-column load/room/surplus, and the moves for the current row.
        # sort_columns_rebalance / sort_rows_rebalance: per column (or per target row) budgets, then
        # the moves along the one line being handled. Index = column for the column pass, line for the row pass.
        self.rb_need = declare(int, size=n)           # empty target sites in this column / row
        self.rb_off = declare(int, size=n)            # atoms off target that this column / row's own pass can still use
        self.rb_take = declare(int, size=n)           # spare atoms = off - need (>= 0)
        self.rb_room = declare(int, size=n)           # empty targets nothing of its own will fill = need - off (>= 0)
        self.rb_c = declare(int)                      # loop index over columns
        self.rb_r = declare(int)                      # loop index over lines
        self.rb_ns = declare(int)                     # spare atoms found on this line / column
        self.rb_nd = declare(int)                     # free destinations found on this line / column
        self.rb_k = declare(int)                      # moves = min(ns, nd)
        self.rb_j = declare(int)                      # loop index over the k moves
        self.rb_pass = declare(int)                   # ROW_PASS_BEFORE_REBALANCE: pass 0 row pass, pass 1 rebalance + row pass
        self.rb_passes = declare(int)
        self.rb_src = declare(int, size=n)            # source column (or line), ascending
        self.rb_dst = declare(int, size=n)            # destination column (or line), ascending
        # sort_rows_lane: empty target columns of the current line, and how many
        self.lane_holes = declare(int, size=n)
        self.lane_nh = declare(int)
        self.lane_i = declare(int)                    # index along the line being planned
        # sort_columns_y_lane: 1 = AOD line holding any target site
        self.lane_line = declare(int, value=[int(any(row)) for row in self.plan.atom_target_list])

    def run(self):
        # for index, element in enumerate(x_tweezer_elements):
        #     frame_rotation_2pi(float(x_tweezer_phases[index]), element)
        x_phases = x_tweezer_phases
        if self.X_PHASES == "optimised":
            from app.impl.aod_slm_transfer_experiment import cached_optimised_phases_2pi, multitone_peak
            # the comb a full batch drops onto: tone k on target column c0 + k
            c0 = min(c for row in self.plan.atom_target_list for c, t in enumerate(row) if t)
            freqs = self.plan.column_IFs[c0:c0 + len(x_tweezer_elements)]
            x_phases = cached_optimised_phases_2pi(freqs)
            print(f"X tone phases (optimised for target columns {c0}-{c0 + len(freqs) - 1}): "
                  f"peak {multitone_peak(freqs, x_phases):.2f} x one tone "
                  f"(Newman {multitone_peak(freqs, x_tweezer_phases):.2f})")
        for index, element in enumerate(x_tweezer_elements):
            frame_rotation_2pi(float(x_phases[index]), element)
        for index, element in enumerate(y_tweezer_elements):
            frame_rotation_2pi(float(y_tweezer_phases[index]), element)
        wait(int(5e9 / 4), "artiq_trigger")
        with for_(self.n, 0, self.n < self.num_shots, self.n + 1):
            qm_debug(INFO, "shot start n=", self.n)
            self.observe.arm()
            qm_debug(INFO, "armed", self.n)
            if self.DO_SORT:
                # self.aod_on()   # AOD tweezers on at the move sources before loading, so atoms load into them  (off: sort_rows ramps its own tones)
                align()
                qm_debug(INFO, "aod on", self.n)
            play("pulse", "artiq_trigger")
            qm_debug(INFO, "go sent", self.n)
            # ARTIQ no longer sends a "started" pulse: 2 triggers per shot (frame 1 ready, shot done).
            # wait_for_trigger("y_tweezer_1")
            # qm_debug(INFO, "trigger 1", self.n)
            # wait(5000, "y_tweezer_1")
            # wait(int(self.artiq_sequence_time * 1e9 / 4), "y_tweezer_1")   # seconds -> 4 ns clock cycles
            assert self.SORT_ROUNDS >= 1, "tof_list needs at least 2 images (before and after the sort)"
            if self.SORT_ROUNDS > 1:
                self.sort_rounds()   # several image -> sort rounds, then the final image
            else:
                wait_for_trigger("y_tweezer_1")   # ARTIQ: image 1 exposed
                qm_debug(INFO, "trigger 1", self.n)
                align() 
                # wait() #camera latency wait, to be written here\
                h = self.observe.start_readout() 
                assign(self.num_actions, h.result())
                qm_debug(INFO, "frame 1 classified, empty sites=", self.num_actions)
                self.populate_atom_locations()
                qm_debug(INFO, "occupancy loaded", self.n)
                assign(self.skip_shot, (self.plan.array_len - self.num_actions) < self._min_loaded_atoms())
                with if_(~self.skip_shot):   # too few atoms in image 1: no moves this shot
                    if self.DO_SORT:
                        # (Now _sort_once does run the row rebalance: the row pass right after it uses the moved atoms.)
                        # No rebalance here: with only one image pair (SORT_ROUNDS == 1) there is no
                        # next round to pick up a relocated atom, so it would just sit wherever this
                        # pass left it. Rebalance only earns its keep between rounds (sort_rounds()).
                        self._sort_once()
                        # self.sort_one_row()   # AOD off during loading; picks atoms up from the static traps
                        # self.sort_one_row_held()
                qm_debug(INFO, "sort done", self.n)
                self.observe.arm()   # every start_readout() needs its own arm(); without it h2 returns -2
                wait_for_trigger("y_tweezer_1")   # ARTIQ: shot done (image 2 taken, MOT unloaded)
                h2 = self.observe.start_readout()
                assign(self.num_actions, h2.result())
                align()
                qm_debug(INFO, "frame 2 classified, empty sites=", self.num_actions)
                self.populate_atom_locations()
            if self.DO_SORT:
                # self.aod_off()   # off together with aod_on
                pass
            long_wait(self.SHOT_GAP_CYCLES, "artiq_trigger")   # a single wait() caps at ~8.6 s
            with stream_processing(): 
                self.atom_location_stream.save_all("atom_location")

    @classmethod
    def build_sort_plan(cls) -> SimpleNamespace:
        """Python-only (no QUA): target occupation and tweezer frequencies the QUA program is
        built from. The initial occupation comes from the camera capture inside `run`."""
        from configuration import NUM_X_TWEEZERS

        if cls.ATOM_TARGET_LOCATION is None or cls.TWEEZER_COLUMN_LOCATION is None or cls.TWEEZER_ROW_LOCATION is None:
            raise RuntimeError(
                "Set ATOM_TARGET_LOCATION, TWEEZER_COLUMN_LOCATION, and TWEEZER_ROW_LOCATION "
                "from DataConfig before building the program"
            )

        total_number_of_tweezers = NUM_X_TWEEZERS
        assert total_number_of_tweezers >= 1

        atom_target_list = [[int(value) for value in row] for row in cls.ATOM_TARGET_LOCATION]
        column_IFs = [int(value) for value in cls.TWEEZER_COLUMN_LOCATION]
        row_IFs = [int(value) for value in cls.TWEEZER_ROW_LOCATION]
        nb_of_rows = len(atom_target_list)
        nb_of_cols = len(atom_target_list[0]) if nb_of_rows else 0
        if nb_of_rows == 0 or nb_of_cols == 0:
            raise ValueError("atom_target_location is empty")
        if any(len(row) != nb_of_cols for row in atom_target_list):
            raise ValueError("atom_target_location must be rectangular")
        if len(column_IFs) != nb_of_cols:
            raise ValueError(
                f"tweezer_column_location has {len(column_IFs)} entries, atom target has {nb_of_cols} columns"
            )
        if len(row_IFs) != nb_of_rows:
            raise ValueError(f"tweezer_row_location has {len(row_IFs)} entries, atom target has {nb_of_rows} rows")

        atom_target_1d = [value for row in atom_target_list for value in row]
        target_frequencies_full = [
            [column_IFs[col] if atom_target_list[row][col] else 0 for col in range(nb_of_cols)]
            for row in range(nb_of_rows)
        ]
        target_frequencies_1d = [value for row in target_frequencies_full for value in row]

        return SimpleNamespace(
            total_number_of_tweezers=total_number_of_tweezers,
            nb_of_cols=nb_of_cols,
            nb_of_rows=nb_of_rows,
            array_len=nb_of_rows * nb_of_cols,
            column_IFs=column_IFs,
            row_IFs=row_IFs,
            atom_target_list=atom_target_list,
            atom_target_1d=atom_target_1d,
            target_frequencies_full=target_frequencies_full,
            target_frequencies_1d=target_frequencies_1d,
        )
    def _min_loaded_atoms(self):
        """MIN_LOADED_ATOMS, or the number of target sites when it is None."""
        if self.MIN_LOADED_ATOMS is None:
            return int(sum(self.plan.atom_target_1d))
        return int(self.MIN_LOADED_ATOMS)

    def populate_atom_locations(self):
        with for_(self.i, 0, self.i < self.plan.array_len, self.i + 1):
            assign(self.atom_location_full_qua[self.i], 1)
        assign(self.remaining, self.observe.available_actions())
        with while_(self.remaining > 0):
            chunk = self.observe.pull_next_actions(self.remaining)
            assign(self.pulled, chunk["num_actions"])
            # Unroll with a Python index. chunk["actions"][qua_var] aborts the process.
            for index in range(MAX_CHUNK_ACTIONS):
                with if_(self.pulled > index):
                    atom_index = chunk["actions"][index]
                    assign(self.atom_location_full_qua[atom_index], 0)
                    qm_debug(INFO, "empty atom index=", atom_index)
            assign(self.remaining, self.remaining - self.pulled)

        with for_(self.i, 0, self.i < self.plan.array_len, self.i + 1):
                save(self.atom_location_full_qua[self.i], self.atom_location_stream)

    def discard_actions(self) -> None:
        """Drain the plan so the next arm() does not fail on a non-empty queue."""
        assign(self.remaining, self.observe.available_actions())
        with while_(self.remaining > 0):
            chunk = self.observe.pull_next_actions(self.remaining)
            assign(self.remaining, self.remaining - chunk["num_actions"])

    @classmethod
    def load_amp_calibration(cls):
        """X/Y `Calibration` objects, loaded (or defaulted) exactly like the host script needs
        them for `check_tweezer_computation_latency` after the job completes."""
        from amplitude_calibration import load_xy_amp_calibration

        # latency_only: factor-1 constant-amplitude chirp. The coef files were fit on 80-120 MHz, outside
        # the current tweezer band, and the polynomial chirp made the program too big to compile in 120 s.
        # Only computation_latency_cc_TofExperiment is read from the files (41 for this chirp).
        return load_xy_amp_calibration(file_name=cls.__name__, latency_only=True)

    def aod_on(self):
        """X tone at every move's source column + Y tone at SORT_ROW, ramped up and held (sticky)."""
        for k in range(len(self.MOVES)):
            update_frequency(x_tweezer_elements[k], self.move_f0[k])
            play("rampup", x_tweezer_elements[k])
        update_frequency(y_tweezer_elements[0], self.y_f0)
        play("rampup", y_tweezer_elements[0])

    def aod_off(self):
        """Ramp the held tones down (rampdown goes 0 -> -A on top of the held +A), then clear the rest."""
        for element in x_tweezer_elements[:len(self.MOVES)] + y_tweezer_elements[:1]:
            play("rampdown", element)
            ramp_to_zero(element)

    def sort_one_row_held(self):
        """Like sort_one_row, but the tones are already on (aod_on), held at each move's source.

        From frame 1's occupancy (source, destination):
          10 -> chirp the source tone to the destination (carries the atom)
          01 -> chirp the (empty) source tone to the destination, pick the atom up, chirp back to the source
          11, 00 -> leave it where it is
        Minimal-jerk chirp f0 + df(10s^3 - 15s^4 + 6s^5) as 1 us segments; the "hold" pulse is zero, so
        the sticky amplitude is unchanged while it moves.
        """
        nb_of_cols = self.plan.nb_of_cols
        row = self.SORT_ROW
        for k, (src, dst) in enumerate(self.MOVES):
            # TRANSPOSED: the atom of X index i, Y index row sits at classifier site (row i, column row).
            src_site, dst_site = ((src * nb_of_cols + row, dst * nb_of_cols + row) if self.TRANSPOSED
                                  else (row * nb_of_cols + src, row * nb_of_cols + dst))
            at_src = self.atom_location_full_qua[src_site]
            at_dst = self.atom_location_full_qua[dst_site]
            assign(self.do_move[k], (at_src == 1) & (at_dst == 0))
            assign(self.do_move_back[k], (at_src == 0) & (at_dst == 1))
        for k in range(len(self.MOVES)):   # one log line per move, however many moves there are
            qm_debug(INFO, f"move {k + 1}=", self.do_move[k])
            qm_debug(INFO, f"move {k + 1} back=", self.do_move_back[k])
        align()

        for k in range(len(self.MOVES)):
            with if_(self.do_move[k]):
                self.move_held(k, self.move_path[k])
            with if_(self.do_move_back[k]):
                self.move_held(k, self.move_path[k])        # empty tweezer to the destination
                self.move_held(k, self.move_back_path[k])   # back to the source with the atom
        align(*all_tweezer_elements, "detector")

    @staticmethod
    def minimal_jerk_path(f_start, f_end):
        """Frequency at the end of each segment: f_start + (f_end - f_start)(10s^3 - 15s^4 + 6s^5), last = f_end."""
        return [int(round(f_start + (f_end - f_start) * (10 * x**3 - 15 * x**4 + 6 * x**5)))
                for x in (k / number_of_segments for k in range(1, number_of_segments + 1))]

    def move_held(self, k, path):
        """Step held X tone k through `path`, one frequency per segment (phase kept continuous).

        Stepping the frequency, not chirping it, means the end point is exactly the last entry: any gap
        between segments only pauses the move. A per-segment chirp overshot (7% in the simulator,
        ~25% on the atoms on 22 Oct), because the chirp kept running in those gaps.
        """
        element, i = x_tweezer_elements[k], self.move_i[k]
        with for_(i, 0, i < number_of_segments, i + 1):
            update_frequency(element, path[i], keep_phase=True)
            play("hold", element, duration=segment_length // 4)

    def sort_one_row(self):
        """Move up to len(MOVES) atoms inside row SORT_ROW only; no other row is touched.

        Each move (src -> dst) runs only if it makes sense, from frame 1's occupancy (src, dst):
          10 -> move   src -> dst (atom at src, dst empty)
          01 -> move   dst -> src (atom at dst, src empty)
          11 -> skip   (both filled)
          00 -> skip   (both empty)
        The moves that run play together, each on its own X tone, with the Y tone holding the row.
        """
        nb_of_cols = self.plan.nb_of_cols
        row = self.SORT_ROW
        for k, (src, dst) in enumerate(self.MOVES):
            # TRANSPOSED: the atom of X index i, Y index row sits at classifier site (row i, column row).
            src_site, dst_site = ((src * nb_of_cols + row, dst * nb_of_cols + row) if self.TRANSPOSED
                                  else (row * nb_of_cols + src, row * nb_of_cols + dst))
            at_src = self.atom_location_full_qua[src_site]
            at_dst = self.atom_location_full_qua[dst_site]
            assign(self.do_move[k], (at_src == 1) & (at_dst == 0))
            assign(self.do_move_back[k], (at_src == 0) & (at_dst == 1))
        assign(self.any_move, self.do_move[0] | self.do_move_back[0])
        for k in range(1, len(self.MOVES)):
            assign(self.any_move, self.any_move | self.do_move[k] | self.do_move_back[k])
        qm_debug(INFO, "move 1=", self.do_move[0])
        qm_debug(INFO, "move 1 back=", self.do_move_back[0])
        align()

        for k in range(len(self.MOVES)):
            with if_(self.do_move[k]):
                play_minimal_jerk_chirp(x_tweezer_elements[k], self.move_f0[k], self.move_df[k],
                                        segment_length, number_of_segments, amp_calibration=self.x_amp_calibration)
            with if_(self.do_move_back[k]):
                play_minimal_jerk_chirp(x_tweezer_elements[k], self.move_back_f0[k], self.move_back_df[k],
                                        segment_length, number_of_segments, amp_calibration=self.x_amp_calibration)
        with if_(self.any_move):
            play_minimal_jerk_chirp(y_tweezer_elements[0], self.y_f0, 0,
                                    segment_length, number_of_segments, amp_calibration=self.y_amp_calibration)
        align(*all_tweezer_elements, "detector")

    def _sort_once(self):
        """One Y-pass + row/eject-pass, off whatever occupancy is in atom_location_full_qua right
        now. Shared by the per-shot and per-round call sites so a rebalance pass can be slotted in
        between two calls without duplicating this pair."""
        if self.DO_Y_PASS:
            self.sort_columns_y()   # fill the target lines along Y first
        if self.DO_REBALANCE:
            self.sort_rows_rebalance()   # spare columns: atoms up/down into lines short of atoms, for the row pass
        if self.DO_EJECT:
            self.sort_rows_windowed()   # leftovers kept outside the target block
            self.eject_surplus()        # every atom not on a target thrown off the array
        else:
            # self.sort_rows()   # full row-by-row sort
            # self.sort_rows_multipass() if self.ROW_PASSES > 1 else self.sort_rows()   # full row-by-row sort
            self._row_pass()

    def _row_pass(self):
        """The row pass selected by LANE_SORT / ROW_PASSES."""
        if self.LANE_SORT:
            self.sort_rows_lane()
        elif self.ROW_PASSES > 1:
            self.sort_rows_multipass()
        else:
            self.sort_rows()

    def _rebalance_budget(self, i):
        """take[i] = spare atoms (off - need), room[i] = holes its own atoms can't fill (need - off)."""
        assign(self.rb_take[i], 0)
        assign(self.rb_room[i], 0)
        with if_(self.rb_off[i] > self.rb_need[i]):
            assign(self.rb_take[i], self.rb_off[i] - self.rb_need[i])
        with if_(self.rb_need[i] > self.rb_off[i]):
            assign(self.rb_room[i], self.rb_need[i] - self.rb_off[i])

    def _rebalance_pair(self, cap):
        """k = min(sources, destinations); spend those k from the budgets."""
        assign(self.rb_k, self.rb_ns)
        with if_(self.rb_nd < self.rb_ns):
            assign(self.rb_k, self.rb_nd)
        # for k in range(cap):
        #     with if_(self.rb_k > k):
        #         assign(self.rb_take[self.rb_src[k]], self.rb_take[self.rb_src[k]] - 1)
        #         assign(self.rb_room[self.rb_dst[k]], self.rb_room[self.rb_dst[k]] - 1)
        # QUA loop: one copy in the program, not one per tone (rb_k <= cap already)
        with for_(self.rb_j, 0, self.rb_j < self.rb_k, self.rb_j + 1):
            assign(self.rb_take[self.rb_src[self.rb_j]], self.rb_take[self.rb_src[self.rb_j]] - 1)
            assign(self.rb_room[self.rb_dst[self.rb_j]], self.rb_room[self.rb_dst[self.rb_j]] - 1)

    def sort_columns_rebalance(self):
        """Round 2+, before the Y-pass: move spare atoms sideways into target columns that have holes.

        Per column (AOD frame), off = atoms on non-target lines (what this column's own Y-pass can
        pull in) and need = its empty target sites. A full column (off > need) has spares; a column
        with need > off has holes nothing of its own will fill. On each non-target line, spares move
        along X onto empty sites of columns with holes -- sources and destinations both ascending, so
        moving atoms never cross. The Y-pass that follows pulls them into the target lines.
        """
        n = self.plan.nb_of_cols
        t0, t1, c0, c1 = self._target_block()
        nx = min(len(x_tweezer_elements), self.REBALANCE_MAX_MOVES)
        occ = self.atom_location_full_qua
        site = lambda col, line: col * n + (n - 1) - line

        # 1. per column: off (atoms on non-target lines) and need (empty target sites)
        with for_(self.rb_c, 0, self.rb_c < n, self.rb_c + 1):
            assign(self.rb_need[self.rb_c], 0)
            assign(self.rb_off[self.rb_c], 0)
            with for_(self.rb_r, 0, self.rb_r < n, self.rb_r + 1):
                with if_((self.rb_r < t0) | (self.rb_r > t1)):
                    with if_(occ[site(self.rb_c, self.rb_r)] == 1):
                        assign(self.rb_off[self.rb_c], self.rb_off[self.rb_c] + 1)
                with if_((self.rb_r >= t0) & (self.rb_r <= t1) & (self.rb_c >= c0) & (self.rb_c <= c1)):
                    with if_(occ[site(self.rb_c, self.rb_r)] == 0):
                        assign(self.rb_need[self.rb_c], self.rb_need[self.rb_c] + 1)
            self._rebalance_budget(self.rb_c)

        # 2. each non-target line: spares (column has take) -> empty sites (column has room), along X
        with for_(self.rp_r, 0, self.rp_r < n, self.rp_r + 1):
            with if_((self.rp_r < t0) | (self.rp_r > t1)):
                assign(self.rb_ns, 0)
                assign(self.rb_nd, 0)
                with for_(self.rp_c, 0, self.rp_c < n, self.rp_c + 1):
                    with if_(occ[site(self.rp_c, self.rp_r)] == 1):
                        with if_((self.rb_take[self.rp_c] > 0) & (self.rb_ns < nx)):
                            assign(self.rb_src[self.rb_ns], self.rp_c)
                            assign(self.rb_ns, self.rb_ns + 1)
                    with else_():
                        with if_((self.rb_room[self.rp_c] > 0) & (self.rb_nd < nx)):
                            assign(self.rb_dst[self.rb_nd], self.rp_c)
                            assign(self.rb_nd, self.rb_nd + 1)
                self._rebalance_pair(nx)

                with if_(self.rb_k > 0):
                    if self.LANE_SORT:   # Y tone holding the line steps half a row aside while X moves
                        cols = self.column_frequencies_qua
                        self._lane_move(y_tweezer_elements[0], self.row_frequencies_qua[self.rp_r],
                                        self._half_spacing(self.plan.row_IFs), x_tweezer_elements[:nx],
                                        lambda k: cols[self.rb_src[k]], lambda k: cols[self.rb_dst[k]], self.rb_k)
                    else:
                        align()
                        play_minimal_jerk_chirp(y_tweezer_elements[0], self.row_frequencies_qua[self.rp_r], 0,
                                                segment_length, number_of_segments, amp_calibration=self.y_amp_calibration)
                        for k in range(nx):
                            with if_(self.rb_k > k):
                                play_minimal_jerk_chirp(
                                    x_tweezer_elements[k],
                                    self.column_frequencies_qua[self.rb_src[k]],
                                    self.column_frequencies_qua[self.rb_dst[k]] - self.column_frequencies_qua[self.rb_src[k]],
                                    segment_length, number_of_segments, amp_calibration=self.x_amp_calibration)
                        align(*all_tweezer_elements, "detector")
                    for k in range(nx):
                        with if_(self.rb_k > k):
                            assign(occ[site(self.rb_src[k], self.rp_r)], 0)
                    for k in range(nx):
                        with if_(self.rb_k > k):
                            assign(occ[site(self.rb_dst[k], self.rp_r)], 1)

    def sort_rows_rebalance(self):
        """Round 2+, after the Y-pass and before the row-pass: move spare atoms between target lines.

        Per target line, off = atoms in non-target columns (what this line's own row-pass can push
        in) and need = its empty target sites. A full line (off > need) has spares; a line with
        need > off has holes nothing on it will fill. In each non-target column, spares move along Y
        (one X tone holds the column, one Y tone per atom) onto empty sites of lines with holes,
        ascending so none cross. The row-pass that follows pushes them into the target columns.
        """
        from configuration import YPASS_X_TONE_AMPLITUDE, YPASS_Y_TONE_AMPLITUDE

        n = self.plan.nb_of_cols
        t0, t1, c0, c1 = self._target_block()
        # ny = min(len(y_tweezer_elements), self.REBALANCE_MAX_MOVES)
        ny = min(len(y_tweezer_elements), self.RB_Y_TONES)
        occ = self.atom_location_full_qua
        site = lambda col, line: col * n + (n - 1) - line

        # 1. per target line: off (atoms in non-target columns) and need (empty target sites)
        with for_(self.rb_r, t0, self.rb_r <= t1, self.rb_r + 1):
            assign(self.rb_need[self.rb_r], 0)
            assign(self.rb_off[self.rb_r], 0)
            with for_(self.rb_c, 0, self.rb_c < n, self.rb_c + 1):
                with if_((self.rb_c < c0) | (self.rb_c > c1)):
                    with if_(occ[site(self.rb_c, self.rb_r)] == 1):
                        assign(self.rb_off[self.rb_r], self.rb_off[self.rb_r] + 1)
                with else_():
                    with if_(occ[site(self.rb_c, self.rb_r)] == 0):
                        assign(self.rb_need[self.rb_r], self.rb_need[self.rb_r] + 1)
            self._rebalance_budget(self.rb_r)

        # 2. each non-target column: spares (line has take) -> empty sites (line has room), along Y
        with for_(self.rp_c, 0, self.rp_c < n, self.rp_c + 1):
            with if_((self.rp_c < c0) | (self.rp_c > c1)):
                assign(self.rb_ns, 0)
                assign(self.rb_nd, 0)
                with for_(self.rp_r, t0, self.rp_r <= t1, self.rp_r + 1):
                    with if_(occ[site(self.rp_c, self.rp_r)] == 1):
                        with if_((self.rb_take[self.rp_r] > 0) & (self.rb_ns < ny)):
                            assign(self.rb_src[self.rb_ns], self.rp_r)
                            assign(self.rb_ns, self.rb_ns + 1)
                    with else_():
                        with if_((self.rb_room[self.rp_r] > 0) & (self.rb_nd < ny)):
                            assign(self.rb_dst[self.rb_nd], self.rp_r)
                            assign(self.rb_nd, self.rb_nd + 1)
                self._rebalance_pair(ny)

                with if_(self.rb_k > 0):
                    if self.LANE_SORT:   # X tone holding the column steps half a column aside while Y moves
                        rows = self.row_frequencies_qua
                        self._lane_move(x_tweezer_elements[0], self.column_frequencies_qua[self.rp_c],
                                        self._half_spacing(self.plan.column_IFs), y_tweezer_elements[:ny],
                                        lambda k: rows[self.rb_src[k]], lambda k: rows[self.rb_dst[k]], self.rb_k,
                                        "_ypass")
                    else:
                        align()
                        # play_minimal_jerk_chirp(x_tweezer_elements[0], self.column_frequencies_qua[self.rp_c], 0,
                        #                         segment_length, number_of_segments, amp_calibration=self.x_amp_calibration,
                        #                         ramp_suffix="_ypass", tone_amplitude=YPASS_X_TONE_AMPLITUDE)
                        # X tone only holds the column (detuning 0): plain ramp up / hold / ramp down, no chirp loop.
                        # Hold = the Y chirp's full real-time length, so X never ramps down before the Y tones do.
                        update_frequency(x_tweezer_elements[0], self.column_frequencies_qua[self.rp_c])
                        play("rampup_ypass", x_tweezer_elements[0])
                        play("hold", x_tweezer_elements[0], duration=number_of_segments * segment_length // 4)
                        play("rampdown_ypass", x_tweezer_elements[0])
                        ramp_to_zero(x_tweezer_elements[0])
                        for k in range(ny):
                            with if_(self.rb_k > k):
                                play_minimal_jerk_chirp(
                                    y_tweezer_elements[k],
                                    self.row_frequencies_qua[self.rb_src[k]],
                                    self.row_frequencies_qua[self.rb_dst[k]] - self.row_frequencies_qua[self.rb_src[k]],
                                    segment_length, number_of_segments, amp_calibration=self.y_amp_calibration,
                                    ramp_suffix="_ypass", tone_amplitude=YPASS_Y_TONE_AMPLITUDE,
                                    timestamps=False)   # no latency-check stream: keeps the compile under the OPX limit
                        align(*all_tweezer_elements, "detector")
                    # for k in range(ny):
                    #     with if_(self.rb_k > k):
                    #         assign(occ[site(self.rp_c, self.rb_src[k])], 0)
                    # for k in range(ny):
                    #     with if_(self.rb_k > k):
                    #         assign(occ[site(self.rp_c, self.rb_dst[k])], 1)
                    # QUA loops: clear every source first, then set every destination
                    with for_(self.rb_j, 0, self.rb_j < self.rb_k, self.rb_j + 1):
                        assign(occ[site(self.rp_c, self.rb_src[self.rb_j])], 0)
                    with for_(self.rb_j, 0, self.rb_j < self.rb_k, self.rb_j + 1):
                        assign(occ[site(self.rp_c, self.rb_dst[self.rb_j])], 1)

    def sort_columns_y(self):
        """Y pass, before sort_rows: in every X column, move atoms along Y into the target lines.

        The row pass can only fill a target line from atoms already in that line; this pass first
        pulls atoms from the other lines in. Per X column (AOD frame; camera site of AOD (r, c) is
        classifier (c, n-1-r), see get_current_row_aod):
          - list the Y lines holding an atom, ascending;
          - <= one atom per target line: move them all, in order, onto the target lines nearest them;
          - more: move a run of consecutive atoms (as many as target lines) onto the target lines, chosen so
            every atom left behind sits outside the target block -- a moving atom never passes over one
            that stays, and moving atoms keep their order, so none cross;
          - one X tone holds the column (detuning 0) while one Y tone per atom chirps it.
        Then the occupancy array is updated so sort_rows sees the new positions.
        """
        from configuration import YPASS_X_TONE_AMPLITUDE, YPASS_Y_TONE_AMPLITUDE

        if self.LANE_SORT:   # atoms on target lines stay; spares move in the half-column lane
            return self.sort_columns_y_lane()
        plan = self.plan
        n = plan.nb_of_cols
        lines = [r for r in range(plan.nb_of_rows) if any(plan.atom_target_list[r])]
        assert lines == list(range(lines[0], lines[-1] + 1)), "Y pass needs the target lines to be one block"
        t0, t1, nt = lines[0], lines[-1], len(lines)
        assert len(y_tweezer_elements) >= nt, f"Y pass needs Y_TWEEZERS >= {nt} target lines in OPX_CQT.py"
        occ = self.atom_location_full_qua
        site = lambda col, line: col * n + (n - 1) - line   # classifier index of AOD (line, col)

        with for_(self.yp_c, 0, self.yp_c < n, self.yp_c + 1):
            # 1. Y lines with an atom in this X column, ascending
            assign(self.yp_m, 0)
            with for_(self.yp_r, 0, self.yp_r < n, self.yp_r + 1):
                with if_(occ[site(self.yp_c, self.yp_r)] == 1):
                    assign(self.yp_lines[self.yp_m], self.yp_r)
                    assign(self.yp_m, self.yp_m + 1)

            # 2. which atoms move, and to which target lines (least total distance)
            assign(self.yp_base, 0)
            assign(self.yp_off, 0)
            assign(self.yp_best, 10000)
            with if_(self.yp_m <= nt):
                # all atoms move: atom j -> line t0 + off + j
                assign(self.yp_k, self.yp_m)
                with for_(self.yp_s, 0, self.yp_s <= nt - self.yp_m, self.yp_s + 1):
                    assign(self.yp_cost, 0)
                    with for_(self.yp_j, 0, self.yp_j < self.yp_m, self.yp_j + 1):
                        assign(self.yp_cost, self.yp_cost + Math.abs(self.yp_lines[self.yp_j] - (t0 + self.yp_s + self.yp_j)))
                    with if_(self.yp_cost < self.yp_best):
                        assign(self.yp_best, self.yp_cost)
                        assign(self.yp_off, self.yp_s)
            with else_():
                # nt consecutive atoms move onto lines t0..t1; the rest must lie outside the block
                assign(self.yp_k, nt)
                with for_(self.yp_s, 0, self.yp_s <= self.yp_m - nt, self.yp_s + 1):
                    assign(self.yp_valid, True)
                    with if_(self.yp_s > 0):
                        with if_(self.yp_lines[self.yp_s - 1] >= t0):
                            assign(self.yp_valid, False)
                    with if_(self.yp_s + nt < self.yp_m):
                        with if_(self.yp_lines[self.yp_s + nt] <= t1):
                            assign(self.yp_valid, False)
                    assign(self.yp_cost, 0)
                    with for_(self.yp_j, 0, self.yp_j < nt, self.yp_j + 1):
                        assign(self.yp_cost, self.yp_cost + Math.abs(self.yp_lines[self.yp_s + self.yp_j] - (t0 + self.yp_j)))
                    with if_(self.yp_valid & (self.yp_cost < self.yp_best)):
                        assign(self.yp_best, self.yp_cost)
                        assign(self.yp_base, self.yp_s)
                with if_(self.yp_best == 10000):   # no safe window (should not happen): leave the column alone
                    assign(self.yp_k, 0)

            # 3. sources / destinations; skip the column when nothing changes line
            assign(self.yp_any, False)
            for k in range(nt):
                with if_(self.yp_k > k):
                    assign(self.yp_src[k], self.yp_lines[self.yp_base + k])
                    assign(self.yp_dst[k], t0 + self.yp_off + k)
                    assign(self.yp_any, self.yp_any | ~(self.yp_src[k] == self.yp_dst[k]))   # QUA has no !=

            # 4. move: X tone holds the column, one Y tone per atom
            with if_(self.yp_any):
                align()
                play_minimal_jerk_chirp(x_tweezer_elements[0], self.column_frequencies_qua[self.yp_c], 0,
                                        segment_length, number_of_segments, amp_calibration=self.x_amp_calibration,
                                        ramp_suffix="_ypass", tone_amplitude=YPASS_X_TONE_AMPLITUDE)
                for k in range(nt):
                    with if_(self.yp_k > k):
                        play_minimal_jerk_chirp(
                            y_tweezer_elements[k],
                            self.row_frequencies_qua[self.yp_src[k]],
                            self.row_frequencies_qua[self.yp_dst[k]] - self.row_frequencies_qua[self.yp_src[k]],
                            segment_length, number_of_segments, amp_calibration=self.y_amp_calibration,
                            ramp_suffix="_ypass", tone_amplitude=YPASS_Y_TONE_AMPLITUDE)
                align(*all_tweezer_elements, "detector")

                # 5. new occupancy for sort_rows: clear every source first, then set every destination
                for k in range(nt):
                    with if_(self.yp_k > k):
                        assign(occ[site(self.yp_c, self.yp_src[k])], 0)
                for k in range(nt):
                    with if_(self.yp_k > k):
                        assign(occ[site(self.yp_c, self.yp_dst[k])], 1)

    def sort_rounds(self):
        """SORT_ROUNDS rounds per shot: ARTIQ image k ready -> classify -> sort; then the final image.

        Each round sorts from a fresh image, so moves that failed in one round are redone in the next.
        Surplus atoms are kept as a reservoir between rounds (sort_rows_windowed leaves them outside the
        target block) and thrown off only in the last round (eject_surplus). Every image's occupancy is
        streamed, so atom_location holds SORT_ROUNDS + 1 maps per shot.
        """
        with for_(self.round, 0, self.round < self.SORT_ROUNDS, self.round + 1):
            wait_for_trigger("y_tweezer_1")   # ARTIQ: image (round + 1) exposed
            qm_debug(INFO, "trigger round=", self.round)
            align()
            h = self.observe.start_readout()
            assign(self.num_actions, h.result())
            qm_debug(INFO, "frame classified, empty sites=", self.num_actions)
            self.populate_atom_locations()
            qm_debug(INFO, "occupancy loaded", self.round)
            with if_(self.round == 0):   # image 1 decides for the whole shot
                assign(self.skip_shot, (self.plan.array_len - self.num_actions) < self._min_loaded_atoms())
            with if_(~self.skip_shot):   # too few atoms in image 1: no moves this shot, images still read
                if self.DO_SORT:
                    # if self.DO_REBALANCE:
                    # Only with the Y-pass: without it, the atoms moved sideways here stay on non-target lines.
                    if self.DO_REBALANCE and self.DO_Y_PASS:
                        # From round 2 on, off the image just taken (what the previous sort actually
                        # achieved): spares of full columns go sideways to columns with holes; the
                        # Y-pass below pulls them in.
                        with if_(self.round > 0):
                            self.sort_columns_rebalance()
                    if self.DO_Y_PASS:
                        self.sort_columns_y()
                        qm_debug(INFO, "y pass done", self.round)
                    if self.ROW_PASS_BEFORE_REBALANCE and self.DO_REBALANCE and self.LANE_SORT and not self.DO_EJECT:
                        # Round 1: one row pass. Round 2+: row pass, rebalance, row pass. A QUA loop, so the
                        # row pass is in the program once (a second copy would make it compile much slower).
                        assign(self.rb_passes, 1)
                        with if_(self.round > 0):
                            assign(self.rb_passes, 2)
                        with for_(self.rb_pass, 0, self.rb_pass < self.rb_passes, self.rb_pass + 1):
                            with if_(self.rb_pass > 0):
                                self.sort_rows_rebalance()
                            self._row_pass()
                    else:
                        if self.DO_REBALANCE:
                            # Spares of full target lines go up/down to lines with holes; the row-pass
                            # below pushes them in.
                            # with if_(self.round > 0):
                            #     self.sort_rows_rebalance()
                            # every round: the row-pass right after uses the moved atoms in the same round
                            # self.sort_rows_rebalance()
                            # Round 2+ only: round 1 goes straight to the row pass.
                            with if_(self.round > 0):
                                self.sort_rows_rebalance()
                        if self.DO_EJECT:
                            self.sort_rows_windowed()
                            qm_debug(INFO, "row pass done", self.round)
                            with if_(self.round == self.SORT_ROUNDS - 1):   # last round only: keep the reservoir until then
                                self.eject_surplus()
                        else:
                            # self.sort_rows()
                            # self.sort_rows_multipass() if self.ROW_PASSES > 1 else self.sort_rows()
                            self._row_pass()
            qm_debug(INFO, "sort done", self.round)
            self.observe.arm()   # every start_readout() needs its own arm()
        wait_for_trigger("y_tweezer_1")   # ARTIQ: shot done (last image taken, MOT unloaded)
        h2 = self.observe.start_readout()
        assign(self.num_actions, h2.result())
        align()
        qm_debug(INFO, "final frame classified, empty sites=", self.num_actions)
        self.populate_atom_locations()

    def _target_block(self):
        """(first, last) target line and (first, last) target column, AOD frame. Rectangle only."""
        T = self.plan.atom_target_list
        lines = [r for r in range(len(T)) if any(T[r])]
        cols = [c for c in range(len(T[0])) if any(T[r][c] for r in range(len(T)))]
        assert lines == list(range(lines[0], lines[-1] + 1)) and cols == list(range(cols[0], cols[-1] + 1)) and \
            all(T[r][c] == (r in lines and c in cols) for r in range(len(T)) for c in range(len(T[0]))), \
            "sort_rows_windowed / eject_surplus need a rectangular target; set DO_EJECT = False for other shapes"
        return lines[0], lines[-1], cols[0], cols[-1]

    def sort_rows_windowed(self):
        """Row pass like sort_rows, but leftovers always end OUTSIDE the target columns.

        Per target line (AOD frame): <= one atom per target column -> all move, in order, onto the nearest
        target columns; more -> a run of consecutive atoms moves onto the target columns, chosen so every atom
        left behind lies outside the block (same rule as sort_columns_y). Moving atoms keep their order and
        never pass over one that stays, so eject_surplus can then throw the leftovers off sideways.
        Updates the occupancy array.
        """
        plan = self.plan
        n = plan.nb_of_cols
        t0, t1, c0, c1 = self._target_block()
        nb = c1 - c0 + 1
        assert len(x_tweezer_elements) >= nb, f"row pass needs X_TWEEZERS >= {nb} target columns"
        occ = self.atom_location_full_qua
        site = lambda col, line: col * n + (n - 1) - line

        with for_(self.rp_r, t0, self.rp_r <= t1, self.rp_r + 1):
            assign(self.rp_m, 0)
            with for_(self.rp_c, 0, self.rp_c < n, self.rp_c + 1):
                with if_(occ[site(self.rp_c, self.rp_r)] == 1):
                    assign(self.rp_cols[self.rp_m], self.rp_c)
                    assign(self.rp_m, self.rp_m + 1)

            assign(self.rp_base, 0)
            assign(self.rp_off, 0)
            assign(self.rp_best, 10000)
            with if_(self.rp_m <= nb):
                assign(self.rp_k, self.rp_m)
                with for_(self.rp_s, 0, self.rp_s <= nb - self.rp_m, self.rp_s + 1):
                    assign(self.rp_cost, 0)
                    with for_(self.rp_j, 0, self.rp_j < self.rp_m, self.rp_j + 1):
                        assign(self.rp_cost, self.rp_cost + Math.abs(self.rp_cols[self.rp_j] - (c0 + self.rp_s + self.rp_j)))
                    with if_(self.rp_cost < self.rp_best):
                        assign(self.rp_best, self.rp_cost)
                        assign(self.rp_off, self.rp_s)
            with else_():
                assign(self.rp_k, nb)
                with for_(self.rp_s, 0, self.rp_s <= self.rp_m - nb, self.rp_s + 1):
                    assign(self.rp_valid, True)
                    with if_(self.rp_s > 0):
                        with if_(self.rp_cols[self.rp_s - 1] >= c0):
                            assign(self.rp_valid, False)
                    with if_(self.rp_s + nb < self.rp_m):
                        with if_(self.rp_cols[self.rp_s + nb] <= c1):
                            assign(self.rp_valid, False)
                    assign(self.rp_cost, 0)
                    with for_(self.rp_j, 0, self.rp_j < nb, self.rp_j + 1):
                        assign(self.rp_cost, self.rp_cost + Math.abs(self.rp_cols[self.rp_s + self.rp_j] - (c0 + self.rp_j)))
                    with if_(self.rp_valid & (self.rp_cost < self.rp_best)):
                        assign(self.rp_best, self.rp_cost)
                        assign(self.rp_base, self.rp_s)
                with if_(self.rp_best == 10000):
                    assign(self.rp_k, 0)

            assign(self.rp_any, False)
            for k in range(nb):
                with if_(self.rp_k > k):
                    assign(self.rp_src[k], self.rp_cols[self.rp_base + k])
                    assign(self.rp_dst[k], c0 + self.rp_off + k)
                    assign(self.rp_any, self.rp_any | ~(self.rp_src[k] == self.rp_dst[k]))   # QUA has no !=

            with if_(self.rp_any):
                align()
                play_minimal_jerk_chirp(y_tweezer_elements[0], self.row_frequencies_qua[self.rp_r], 0,
                                        segment_length, number_of_segments, amp_calibration=self.y_amp_calibration)
                for k in range(nb):
                    with if_(self.rp_k > k):
                        play_minimal_jerk_chirp(
                            x_tweezer_elements[k],
                            self.column_frequencies_qua[self.rp_src[k]],
                            self.column_frequencies_qua[self.rp_dst[k]] - self.column_frequencies_qua[self.rp_src[k]],
                            segment_length, number_of_segments, amp_calibration=self.x_amp_calibration)
                align(*all_tweezer_elements, "detector")
                for k in range(nb):
                    with if_(self.rp_k > k):
                        assign(occ[site(self.rp_src[k], self.rp_r)], 0)
                for k in range(nb):
                    with if_(self.rp_k > k):
                        assign(occ[site(self.rp_dst[k], self.rp_r)], 1)

    def eject_surplus(self):
        """Throw every atom that is not on a target off the array, along X, one AOD line at a time.

        On each line the surplus atoms on one side (left of the target columns, or right of them; on a line
        with no targets: columns 0-5 left, 6-10 right) are moved together, outermost first, to release points
        EJECT_SITES + 0..4 column spacings past that edge of the array, keeping their order -- so none crosses
        another atom -- and released where no static trap is. Two rounds per side cover up to 2 x X_TWEEZERS
        atoms. Needs sort_rows_windowed first, so no surplus atom sits between targets.
        """
        plan = self.plan
        n = plan.nb_of_cols
        t0, t1, c0, c1 = self._target_block()
        nx = len(x_tweezer_elements)
        occ = self.atom_location_full_qua
        site = lambda col, line: col * n + (n - 1) - line
        cols_hz = plan.column_IFs
        spacing = int(round((cols_hz[-1] - cols_hz[0]) / (len(cols_hz) - 1)))   # Hz per column

        with for_(self.rp_r, 0, self.rp_r < n, self.rp_r + 1):
            # surplus columns on this line: < ej_lo (left) or > ej_hi (right)
            with if_((self.rp_r >= t0) & (self.rp_r <= t1)):
                assign(self.ej_lo, c0)
                assign(self.ej_hi, c1)
            with else_():
                assign(self.ej_lo, n // 2 + 1)      # columns 0..5 go left
                assign(self.ej_hi, n // 2)          # columns 6..10 go right
            # 4 passes in a QUA loop (not unrolled, so each chirp is written into the program once):
            # left side twice, then right side twice -- a side holds at most 6 surplus atoms, nx per pass
            with for_(self.ej_pass, 0, self.ej_pass < 4, self.ej_pass + 1):
                assign(self.ej_left, self.ej_pass < 2)
                with if_(self.ej_left):
                    assign(self.ej_edge, int(cols_hz[0]))
                    assign(self.ej_sign, -1)
                with else_():
                    assign(self.ej_edge, int(cols_hz[-1]))
                    assign(self.ej_sign, 1)
                # pick up to nx surplus atoms on this side, outermost first
                assign(self.ej_n, 0)
                with for_(self.rp_c, 0, self.rp_c < n, self.rp_c + 1):
                    with if_(self.ej_left):
                        assign(self.ej_col, self.rp_c)
                        assign(self.ej_in, self.ej_col < self.ej_lo)
                    with else_():
                        assign(self.ej_col, (n - 1) - self.rp_c)
                        assign(self.ej_in, self.ej_col > self.ej_hi)
                    with if_(self.ej_in & (self.ej_n < nx)):
                        with if_(occ[site(self.ej_col, self.rp_r)] == 1):
                            assign(self.ej_c[self.ej_n], self.ej_col)
                            assign(self.ej_n, self.ej_n + 1)
                with if_(self.ej_n > 0):
                    align()
                    play_minimal_jerk_chirp(y_tweezer_elements[0], self.row_frequencies_qua[self.rp_r], 0,
                                            segment_length, number_of_segments, amp_calibration=self.y_amp_calibration)
                    for j in range(nx):
                        with if_(self.ej_n > j):
                            # release point of the j-th of ej_n atoms (j = 0 outermost): the innermost lands
                            # EJECT_SITES past the edge, each further one one spacing more -- order kept
                            play_minimal_jerk_chirp(
                                x_tweezer_elements[j],
                                self.column_frequencies_qua[self.ej_c[j]],
                                self.ej_edge + self.ej_sign * ((self.EJECT_SITES - 1 - j + self.ej_n) * spacing)
                                - self.column_frequencies_qua[self.ej_c[j]],
                                segment_length, number_of_segments, amp_calibration=self.x_amp_calibration)
                    align(*all_tweezer_elements, "detector")
                    for j in range(nx):
                        with if_(self.ej_n > j):
                            assign(occ[site(self.ej_c[j], self.rp_r)], 0)

    def sort_rows_multipass(self):
        """Row pass like sort_rows (k-th atom -> k-th target), in up to ROW_PASSES batches per line, one image.

        A batch takes up to X_TWEEZERS moves: left-movers from the left first, then right-movers from the
        right, so no moving atom passes or lands on one that stays this batch. A right-mover that would
        reach an atom with no target (it never moves) is left out. Moved atoms are marked in the occupancy
        (assumed success: failures only show on the next image). Atoms already in place get no tone.
        Same chirp copies as sort_rows: the batches run in a QUA loop.
        """
        plan = self.plan
        n = plan.nb_of_cols
        nx = len(x_tweezer_elements)
        occ = self.atom_location_full_qua
        site = lambda col, line: col * n + (n - 1) - line   # AOD (line, col) -> classifier site

        with for_(self.rp_r, 0, self.rp_r < n, self.rp_r + 1):
            with for_(self.mp_pass, 0, self.mp_pass < self.ROW_PASSES, self.mp_pass + 1):
                # atoms on this line, ascending column
                assign(self.rp_m, 0)
                with for_(self.rp_c, 0, self.rp_c < n, self.rp_c + 1):
                    with if_(occ[site(self.rp_c, self.rp_r)] == 1):
                        assign(self.mp_cols[self.rp_m], self.rp_c)
                        assign(self.rp_m, self.rp_m + 1)
                assign(self.mp_N, self.rp_m)
                with if_(self.mp_nt[self.rp_r] < self.mp_N):
                    assign(self.mp_N, self.mp_nt[self.rp_r])
                assign(self.mp_base, self.rp_r * n)   # this line's block in mp_tgt
                # atom j -> target j (j < N); left-movers first, ascending
                assign(self.mp_t, 0)
                with for_(self.rp_j, 0, self.rp_j < self.mp_N, self.rp_j + 1):
                    assign(self.mp_a, self.mp_cols[self.rp_j])
                    assign(self.mp_b, self.mp_tgt[self.mp_base + self.rp_j])
                    with if_(self.mp_t < nx):
                        with if_(self.mp_a > self.mp_b):
                            assign(self.rp_src[self.mp_t], self.mp_a)
                            assign(self.rp_dst[self.mp_t], self.mp_b)
                            assign(self.mp_t, self.mp_t + 1)
                # then right-movers, descending; each one left out becomes a wall for those left of it
                assign(self.mp_lim, n)
                with if_(self.rp_m > self.mp_N):
                    assign(self.mp_lim, self.mp_cols[self.mp_N])   # first atom without a target
                # counting up with j = N-1-i (no counting-down loop)
                with for_(self.rp_s, 0, self.rp_s < self.mp_N, self.rp_s + 1):
                    assign(self.rp_j, self.mp_N - 1 - self.rp_s)
                    assign(self.mp_a, self.mp_cols[self.rp_j])
                    assign(self.mp_b, self.mp_tgt[self.mp_base + self.rp_j])
                    with if_(self.mp_a < self.mp_b):
                        assign(self.mp_ok, False)
                        with if_(self.mp_t < nx):
                            with if_(self.mp_b < self.mp_lim):
                                assign(self.mp_ok, True)
                        with if_(self.mp_ok):
                            assign(self.rp_src[self.mp_t], self.mp_a)
                            assign(self.rp_dst[self.mp_t], self.mp_b)
                            assign(self.mp_t, self.mp_t + 1)
                        with else_():
                            assign(self.mp_lim, self.mp_a)
                assign(self.rp_any, self.mp_t > 0)
                for k in range(nx):
                    assign(self.mp_go[k], self.mp_t > k)
                    # plain per-tone start/detuning, as sort_rows: the chirp loop re-reads the detuning every segment
                    with if_(self.mp_go[k]):
                        assign(self.mp_f0[k], self.column_frequencies_qua[self.rp_src[k]])
                        assign(self.mp_df[k], self.column_frequencies_qua[self.rp_dst[k]] - self.mp_f0[k])

                # same play pattern as sort_rows: unconditional align, each tone guarded on its own
                align()
                for k in range(nx):
                    with if_(self.mp_go[k]):
                        play_minimal_jerk_chirp(x_tweezer_elements[k], self.mp_f0[k], self.mp_df[k],
                                                segment_length, number_of_segments, amp_calibration=self.x_amp_calibration)
                with if_(self.rp_any):
                    play_minimal_jerk_chirp(y_tweezer_elements[0], self.row_frequencies_qua[self.rp_r], 0,
                                            segment_length, number_of_segments, amp_calibration=self.y_amp_calibration)
                align(*all_tweezer_elements, "detector")
                # sources emptied first, then destinations filled (a source can be another's destination)
                for k in range(nx):
                    with if_(self.mp_go[k]):
                        assign(self.mp_site, site(self.rp_src[k], self.rp_r))
                        assign(occ[self.mp_site], 0)
                for k in range(nx):
                    with if_(self.mp_go[k]):
                        assign(self.mp_site, site(self.rp_dst[k], self.rp_r))
                        assign(occ[self.mp_site], 1)

    def _lane_glide(self, element, start_frequency, detuning, segments=number_of_segments):
        """Minimal-jerk frequency move of a tone that is already on; takes segments * segment_length.

        Frequency is stepped, phase-continuous, so the tone ends exactly on start + detuning. The shape is
        computed / 16 because the QUA fixed type stops at 8 (10s^3 would overflow), then shifted back by << 4.
        """
        step = 1 / segments
        tau, shape = declare(fixed), declare(fixed)
        f0, df, frequency = declare(int), declare(int), declare(int)
        assign(f0, start_frequency)
        assign(df, detuning)
        with for_(tau, step, tau < 1 - 0.5 * step, tau + step):
            assign(shape, tau * tau * tau * (0.625 + tau * (-0.9375 + 0.375 * tau)))
            assign(frequency, f0 + (Cast.mul_int_by_fixed(df, shape) << 4))
            update_frequency(element, frequency, keep_phase=True)
            play("hold", element, duration=segment_length // 4)
        assign(frequency, f0 + df)
        update_frequency(element, frequency, keep_phase=True)
        play("hold", element, duration=segment_length // 4)

    def _lane_best_start(self, sliding, n_sliding, other, other_start, result):
        """Start index in `sliding` whose rp_k consecutive entries are closest to other[other_start:]."""
        assign(self.rp_best, 100000)
        assign(result, 0)
        with for_(self.rp_s, 0, self.rp_s <= n_sliding - self.rp_k, self.rp_s + 1):
            assign(self.rp_cost, 0)
            with for_(self.rp_j, 0, self.rp_j < self.rp_k, self.rp_j + 1):
                assign(self.rp_cost, self.rp_cost + Math.abs(sliding[self.rp_s + self.rp_j] - other[other_start + self.rp_j]))
            with if_(self.rp_cost < self.rp_best):
                assign(self.rp_best, self.rp_cost)
                assign(result, self.rp_s)

    @staticmethod
    def _half_spacing(IFs):
        """Half the mean tone spacing (Hz): the lane between two rows / columns."""
        return int(round((IFs[-1] - IFs[0]) / (len(IFs) - 1) / 2))

    def _lane_move(self, holder, holder_frequency, half, movers, source, destination, count, ramp=""):
        """Move `count` atoms along a line in the lane half a site beside it, past the atoms that stay.

        holder: the one tone on the other axis that holds the line; movers[k] carries an atom from
        source(k) to destination(k) (QUA frequencies). Ramp up -> holder steps aside by `half` ->
        movers travel (chirp_pulse_length) -> holder steps back -> ramp down. Tones are sticky, so they
        hold during align(). ramp="_ypass" uses the Y-pass ramp amplitudes (column moves).
        """
        shift_segments = int(round(self.LANE_SHIFT_TIME_US * 1000 / segment_length))
        assert shift_segments >= 2, "LANE_SHIFT_TIME_US is too short for a minimal-jerk move"
        align()
        update_frequency(holder, holder_frequency)
        play("rampup" + ramp, holder)
        for k, element in enumerate(movers):
            with if_(count > k):
                update_frequency(element, source(k))
                play("rampup" + ramp, element)
        align(*all_tweezer_elements)
        self._lane_glide(holder, holder_frequency, half, shift_segments)   # step aside
        align(*all_tweezer_elements)
        for k, element in enumerate(movers):
            with if_(count > k):
                self._lane_glide(element, source(k), destination(k) - source(k))
        align(*all_tweezer_elements)
        self._lane_glide(holder, holder_frequency + half, -half, shift_segments)   # step back
        align(*all_tweezer_elements)
        play("rampdown" + ramp, holder)
        ramp_to_zero(holder)
        for k, element in enumerate(movers):
            with if_(count > k):
                play("rampdown" + ramp, element)
                ramp_to_zero(element)
        align(*all_tweezer_elements, "detector")

    def _lane_plan(self, is_target, occupied, cap, src, dst):
        """One line (index lane_i = 0..n-1 along it): spares (atom, not target) -> holes (target, empty).

        Sets rp_k = min(spares, holes, cap) pairs: rp_k consecutive spares onto rp_k consecutive holes, in
        order (tones never cross), the closest such runs. Python mirror: sort_loss_analysis.lane_pairs.
        """
        n, i = self.plan.nb_of_cols, self.lane_i
        assign(self.rp_m, 0)
        assign(self.lane_nh, 0)
        with for_(i, 0, i < n, i + 1):
            with if_(is_target(i)):
                with if_(occupied(i) == 0):
                    assign(self.lane_holes[self.lane_nh], i)
                    assign(self.lane_nh, self.lane_nh + 1)
            with else_():
                with if_(occupied(i) == 1):
                    assign(self.rp_cols[self.rp_m], i)
                    assign(self.rp_m, self.rp_m + 1)
        assign(self.rp_k, self.rp_m)
        with if_(self.lane_nh < self.rp_k):
            assign(self.rp_k, self.lane_nh)
        with if_(cap < self.rp_k):
            assign(self.rp_k, cap)
        with if_(self.rp_k > 0):
            self._lane_best_start(self.rp_cols, self.rp_m, self.lane_holes, 0, self.rp_base)
            self._lane_best_start(self.lane_holes, self.lane_nh, self.rp_cols, self.rp_base, self.rp_off)
            for k in range(cap):
                with if_(self.rp_k > k):
                    assign(src[k], self.rp_cols[self.rp_base + k])
                    assign(dst[k], self.lane_holes[self.rp_off + k])

    def sort_rows_lane(self):
        """Row pass that leaves every atom on a target where it is.

        Per AOD line: spares (atoms off target) go to holes (empty targets) with X tones, while the Y tone
        holding the line steps half a row aside, so they pass between the rows, not over parked atoms.
        """
        n, nx = self.plan.nb_of_cols, len(x_tweezer_elements)
        occ, rows, cols = self.atom_location_full_qua, self.row_frequencies_qua, self.column_frequencies_qua
        with for_(self.rp_r, 0, self.rp_r < n, self.rp_r + 1):
            self._lane_plan(lambda c: self.atom_target_full_qua[self.rp_r * n + c] == 1,
                            lambda c: occ[c * n + (n - 1) - self.rp_r], nx, self.rp_src, self.rp_dst)
            with if_(self.rp_k > 0):
                self._lane_move(y_tweezer_elements[0], rows[self.rp_r], self._half_spacing(self.plan.row_IFs),
                                x_tweezer_elements, lambda k: cols[self.rp_src[k]], lambda k: cols[self.rp_dst[k]],
                                self.rp_k)
                # occupancy after the move, so a rebalance after this pass sees the freed sites
                with for_(self.rb_j, 0, self.rb_j < self.rp_k, self.rb_j + 1):
                    assign(occ[self.rp_src[self.rb_j] * n + (n - 1) - self.rp_r], 0)
                with for_(self.rb_j, 0, self.rb_j < self.rp_k, self.rb_j + 1):
                    assign(occ[self.rp_dst[self.rb_j] * n + (n - 1) - self.rp_r], 1)

    def sort_columns_y_lane(self):
        """Y pass that leaves every atom on a target line where it is (LANE_SORT; else sort_columns_y).

        Per AOD column: atoms on non-target lines go to empty sites of the target lines with Y tones, while
        the X tone holding the column steps half a column aside. Updates the occupancy for the row pass.
        """
        n, ny = self.plan.nb_of_cols, len(y_tweezer_elements)
        occ, rows, cols = self.atom_location_full_qua, self.row_frequencies_qua, self.column_frequencies_qua
        site = lambda col, line: col * n + (n - 1) - line
        with for_(self.yp_c, 0, self.yp_c < n, self.yp_c + 1):
            self._lane_plan(lambda r: self.lane_line[r] == 1, lambda r: occ[site(self.yp_c, r)], ny,
                            self.yp_src, self.yp_dst)
            with if_(self.rp_k > 0):
                self._lane_move(x_tweezer_elements[0], cols[self.yp_c], self._half_spacing(self.plan.column_IFs),
                                y_tweezer_elements, lambda k: rows[self.yp_src[k]], lambda k: rows[self.yp_dst[k]],
                                self.rp_k, "_ypass")
                with for_(self.rb_j, 0, self.rb_j < self.rp_k, self.rb_j + 1):
                    assign(occ[site(self.yp_c, self.yp_src[self.rb_j])], 0)
                with for_(self.rb_j, 0, self.rb_j < self.rp_k, self.rb_j + 1):
                    assign(occ[site(self.yp_c, self.yp_dst[self.rb_j])], 1)

    def sort_rows(self):
        plan = self.plan
        assert plan.nb_of_rows == plan.nb_of_cols, "get_current_row_aod's camera->AOD index needs a square grid"
        with for_(self.current_row, 0, self.current_row < plan.nb_of_rows, self.current_row + 1):
            # atom_location_qua, atom_target_qua, target_frequencies_qua = get_current_row(   # old: identity frame
            atom_location_qua, atom_target_qua, target_frequencies_qua = get_current_row_aod(   # camera -> AOD frame
                self.current_row,
                plan.nb_of_cols,
                self.atom_location_full_qua,
                self.atom_target_full_qua,
                self.target_frequencies_full_qua,
            )
            number_of_tweezers = find_number_of_tweezers(
                atom_location_qua, atom_target_qua, plan.total_number_of_tweezers
            )
            frequencies_qua, detunings_qua = assign_tweezers_to_atoms(
                number_of_tweezers,
                plan.total_number_of_tweezers,
                atom_location_qua,
                self.column_frequencies_qua,
                target_frequencies_qua,
                plan.nb_of_cols,
            )

            # An atom already on its target gets no tone: zero-distance moves lost ~43% of atoms, and
            # success falls with the number of tones playing. No path crosses a skipped atom (order kept).
            assign(self.any_move, False)
            for index in range(len(x_tweezer_elements)):
                with if_(number_of_tweezers > index):
                    # assign(self.any_move, self.any_move | ~(detunings_qua[index] == 0))   # QUA has no !=
                    # "detuning != 0" without ~: with ~ no tone played in run 160140 (no atom moved)
                    assign(self.any_move, self.any_move | (detunings_qua[index] > 0) | (detunings_qua[index] < 0))

            # force to wait until the calculation is completed
            align()

            for index, element in enumerate(x_tweezer_elements):
                # with if_(number_of_tweezers > index):
                # with if_((number_of_tweezers > index) & ~(detunings_qua[index] == 0)):
                with if_((number_of_tweezers > index) & ((detunings_qua[index] > 0) | (detunings_qua[index] < 0))):
                    play_minimal_jerk_chirp(
                        element,
                        frequencies_qua[index],
                        detunings_qua[index],
                        segment_length,
                        number_of_segments,
                        amp_calibration=self.x_amp_calibration,
                    )

                    # play the y-tweezer along if there is any x-tweezer assigned
                    # if index == 0:
                    #     play_minimal_jerk_chirp(
                    #         y_tweezer_elements[0],
                    #         self.row_frequencies_qua[self.current_row],
                    #         0,
                    #         segment_length,
                    #         number_of_segments,
                    #         amp_calibration=self.y_amp_calibration,
                    #     )
            # play the y-tweezer along if any x-tweezer moves (tone 1 may now be skipped)
            with if_(self.any_move):
                play_minimal_jerk_chirp(
                    y_tweezer_elements[0],
                    self.row_frequencies_qua[self.current_row],
                    0,
                    segment_length,
                    number_of_segments,
                    amp_calibration=self.y_amp_calibration,
                )
            align(*all_tweezer_elements, "detector")