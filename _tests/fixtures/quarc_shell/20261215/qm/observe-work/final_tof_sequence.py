import quarc
import numpy as np
import yaml
from quarc_observe import ConditionalLoadConfig, MatchedFilterConfig, Observe, ObserveModuleConfig
from quarc_observe.interfaces import FrameTransferInterface, ObserveInterface
from shared import (CURRENT_DIR, DataConfig, default_output_dir, camera_config, fetch_job_result,
                    calibration_patch_size, capture_frames_async, save_frames, calibrate_atom_classifier,
                    print_frame_timing, plot_frames, plot_frame)
import importlib
import sys
import time
from pathlib import Path

CQT_NAA_ROOT = Path("/home/opxinterfacepc/Desktop/cqt-naa")
PARAMS_YAML_PATH = Path("experiments/tof_tweezer/tof_tweezer_sequence.yaml")

# Calibration run: slow shots so every frame's pixels get pulled, skip the sort,
# then build a new classifier bundle from this run's own frames.
CALIBRATE = False #True = build a new calibration bundle from this run's frames, then exit
CALIBRATION_GAP_S = 0.2                     # > pixel-pull time (10-30 s measured in this repo)
# CALIBRATION_BUNDLE_DIR = CURRENT_DIR / "classical/data/calibration_bundle_tof"
# 21x21 SLM array: own folder, so the 11x11 bundle (calibration_bundle_tof) is not overwritten.
# CALIBRATION_BUNDLE_DIR = CURRENT_DIR / "classical/data/calibration_bundle_tof_21x21"
# CALIBRATION_GRID = (21, 21)   # (rows, cols) of sites the classifier is calibrated on; None = DATA_CONFIG grid
# 15x15 AOD grid (DATA_CONFIG grid_rows/cols = 15): own folder, the 11x11 and 21x21 bundles stay untouched.
# CALIBRATION_BUNDLE_DIR = CURRENT_DIR / "classical/data/calibration_bundle_tof_15x15"
# CALIBRATION_GRID = None   # None = DATA_CONFIG grid (15x15)
# 21x21 AOD grid (DATA_CONFIG grid_rows/cols = 21): new folder, _21x21 and _21x21_fixed stay untouched.
# CALIBRATION_BUNDLE_DIR = CURRENT_DIR / "classical/data/calibration_bundle_tof_21x21_aod"
# Every calibration gets its own folder: the bundle in use is never overwritten (only "y" switches DATA_CONFIG to it).
CALIBRATION_BUNDLE_DIR = CURRENT_DIR / f"classical/data/calibration_bundle_tof_21x21_aod_{time.strftime('%Y%m%d_%H%M%S')}"
CALIBRATION_GRID = None   # None = DATA_CONFIG grid (21x21)
# Pull every camera frame to the PC and save it (always needed for calibration).
SAVE_FRAMES = True
# FRAMES_PER_SHOT = 2      # readouts per shot in TofExperiment.run(): before and after the sort
# One readout per image in tof_list: before the sort, after each sorting round (TofExperiment.SORT_ROUNDS).
FRAMES_PER_SHOT = len(yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["scan"]["tof_list"])
PNG_SHOTS = yaml.safe_load((CQT_NAA_ROOT / PARAMS_YAML_PATH).read_text())["scan"]["num_shots"]           # write PNGs (frame + classifier overlay) for this many shots; 0 = none


# Copied, not imported: importing artiq_test_2 would run its whole experiment at import time.
def _start_artiq_sequence(runner_path) -> None:
    """Run a cqt-naa ARTIQ experiment runner in-process; blocks until the ARTIQ sequence finishes.

    Requires `artiq_session` already running in cqt-naa/controller/ARTIQ. Call this AFTER
    quarc.run has deployed the OPX, so the OPX is already parked waiting for ARTIQ's triggers.
    """
    runner_path = Path(runner_path)
    sys.path.insert(0, str(runner_path.parent))

    runner_module = importlib.import_module(runner_path.stem)
    runner_module.run()


root = CURRENT_DIR
import app                      # registers the contracts in app/modules/
quarc.build(root)               # generates TofExperimentBase from app/modules/tof_experiment.py
sys.path.insert(0, str(root)); sys.path.insert(0, str(root / ".quarc" / "build"))

# patch_size = calibration_patch_size(DataConfig["calibration_bundle_dir"])
# classifier_cfg = MatchedFilterConfig(calibration_dir=DataConfig["calibration_bundle_dir"], patch_size=patch_size)
if CALIBRATE:   # no bundle at all: Observe only hands over the frames, the new bundle is built from them below
    from quarc_observe import MockClassifierConfig, NoOpPlannerConfig
    classifier_cfg, planner_cfg = MockClassifierConfig(), NoOpPlannerConfig()   # as capture_frames() in shared.py
else:
    patch_size = calibration_patch_size(DataConfig["calibration_bundle_dir"])
    classifier_cfg = MatchedFilterConfig(calibration_dir=DataConfig["calibration_bundle_dir"], patch_size=patch_size)
    planner_cfg = ConditionalLoadConfig()

observe = quarc.module(Observe, target="opc",  # "local" has no OPNIC transport
    transport={ObserveInterface: quarc.Transport.OPNIC, FrameTransferInterface: quarc.Transport.GRPC},
    config=ObserveModuleConfig(camera_config=camera_config("teledyne"),        # teledyne camera
                               classifier_config=classifier_cfg,
                               # planner_config=ConditionalLoadConfig(), enable_latency_tracking=True,
                               planner_config=planner_cfg, enable_latency_tracking=True,
                               capture_last_frame=True))  # lets the host pull each frame's pixels

from app.impl.tof_experiment import TofExperiment

# target = [[0] * 11 for _ in range(11)]
# target[0][1] = 1
# TofExperiment.ATOM_TARGET_LOCATION = target 
TofExperiment.ATOM_TARGET_LOCATION    = DataConfig["atom_target_location"]
TofExperiment.TWEEZER_COLUMN_LOCATION = DataConfig["tweezer_column_location"]
TofExperiment.TWEEZER_ROW_LOCATION    = DataConfig["tweezer_row_location"]
# The Y-pass and rebalance only work on a filled rectangular target; any other shape (e.g. "CQT") runs
# the row-pass only. Switch back to the block: copy atom_target_location_block7x7 in DATA_CONFIG_CQT.json.
_t = np.array(TofExperiment.ATOM_TARGET_LOCATION, dtype=bool)
_lines, _cols = np.flatnonzero(_t.any(1)), np.flatnonzero(_t.any(0))
if not _t[_lines[0]:_lines[-1] + 1, _cols[0]:_cols[-1] + 1].all():
    TofExperiment.DO_Y_PASS = False
    TofExperiment.DO_REBALANCE = False
    print("Target is not a rectangle: row-pass only (Y-pass and rebalance off)")
# Y-pass off: with a 15x15 target it needs 16 chirp copies and the OPX compile timed out. True = back on.
TofExperiment.DO_Y_PASS = False   # comment out to turn the Y-pass back on (class default)
# TofExperiment.DO_REBALANCE = False   # comment out to turn rebalance back on (class default; needs SORT_ROUNDS > 1)
# Rebalance on: spare-column atoms move up/down (RB_Y_TONES Y tones) into short lines before every row pass.
TofExperiment.SHOT_GAP_CYCLES = int(10e-3 * 1e9 / 4)   # 10 ms between shots (was 200 ms)

if CALIBRATE:
    TofExperiment.SHOT_GAP_CYCLES = int(CALIBRATION_GAP_S * 1e9 / 4)
    TofExperiment.DO_SORT = False
plan = TofExperiment.build_sort_plan()  # after the targets above: it reads them
# The calibrations this program is built with: the latency check below corrects relative to these.
x_amp_calibration, y_amp_calibration = TofExperiment.load_amp_calibration()
experiment = quarc.module(TofExperiment, observe=observe, target="opx")

# The 15+15 tweezer / 21x21 program takes > 120 s to compile on the OPX (qm's default call timeout,
# which quarc.timeouts does not cover). Give every QuantumMachinesManager quarc opens 10 min instead.
import qm
_qmm_init = qm.QuantumMachinesManager.__init__
qm.QuantumMachinesManager.__init__ = lambda self, *a, timeout=None, **k: _qmm_init(self, *a, timeout=max(timeout or 0, 600), **k)

# The whole run() is one unary call: no ceiling for slow calibration runs.
# Per-shot margin raised 4 -> 40s: sort_columns_rebalance + the post-rebalance re-sort run a second
# full Y-pass/row-pass every round, which measured at ~16 s/shot real-time compute (vs ~2 s before) --
# a 2-shot run hit DEADLINE_EXCEEDED at 152.9s against the old 128.4s budget.
job = quarc.run(experiment.run, root=root, debug=quarc.Debug(level=quarc.INFO, timing=True),
                timeouts=quarc.timeouts(unary_call=TofExperiment.num_shots
                                        * ((CALIBRATION_GAP_S if CALIBRATE else 0.2) + 40) + 180))
try:
    # Start pulling frames before ARTIQ runs; it polls Observe in the background.
    if SAVE_FRAMES:
        # timeout is for ALL frames: every shot (~1.9 s + gap) plus OPX/ARTIQ start-up margin.
        # frames = capture_frames_async(job, count=TofExperiment.num_shots * FRAMES_PER_SHOT,
        #                               timeout=TofExperiment.num_shots * (CALIBRATION_GAP_S + 2) + 60)
        frames = capture_frames_async(job, count=TofExperiment.num_shots * FRAMES_PER_SHOT,
                                      timeout=TofExperiment.num_shots * (CALIBRATION_GAP_S + 40) + 60,
                                      allow_missing=True)   # one lost frame must not cost the other frames
    _start_artiq_sequence(CQT_NAA_ROOT / "experiments/tof_tweezer/tof_tweezer_run.py")
    job.wait(timeout=float("inf"))
    if job.status.trigger_error:
        raise RuntimeError(job.status.trigger_error)
    if SAVE_FRAMES:
        try:
            frames = frames.result(timeout=120)
            good = [f for f in frames if f is not None]
            if not good:
                raise RuntimeError("no frame could be pulled")
            # A missing frame becomes a blank one, so frames stay in shot order (shot 0 image 1, 2, 3, ...).
            frames = [f if f is not None else np.zeros_like(np.asarray(good[0])) for f in frames]
        except Exception as e:   # a slow pixel pull must not cost the run's occupancy data
            print(f"WARNING: frames not saved ({type(e).__name__}: {e})")
            frames = None
    # The OPX's qm_debug timestamps; only readable before job.stop().
    timing_rows = []
    for _ in range(100):
        records = job.timing()
        timing_rows = [r for g in records.values() for r in g] if isinstance(records, dict) else list(records)
        if any(r.get("kind") == "call" for r in timing_rows):
            break
        time.sleep(0.1)
finally:
    job.stop()

out_dir = default_output_dir(__file__)   # data_local/YYYYMMDD/HHMMSS_final_tof_sequence/
out_dir.mkdir(parents=True, exist_ok=True)
if SAVE_FRAMES and frames is not None:
    save_frames(frames, out_dir / "frames")  # frame_0001.raw ... FRAMES_PER_SHOT per shot

# Calibration run: build the new bundle from this run's frames and stop here. Everything below (occupancy maps,
# overlays) needs a bundle, and this run had none. (Was at the end of the file; that copy is commented out.)
if CALIBRATE:
    if not (SAVE_FRAMES and frames is not None):
        sys.exit("Calibration run: no frames were saved, so there is nothing to calibrate on.")
    print("Calibrating atom classifier on this run's frames...")
    calibrate_atom_classifier(
        image_dir=out_dir / "frames",
        grid_rows=CALIBRATION_GRID[0] if CALIBRATION_GRID else DataConfig.get("grid_rows", None),
        grid_cols=CALIBRATION_GRID[1] if CALIBRATION_GRID else DataConfig.get("grid_cols", None),
        output_dir=CALIBRATION_BUNDLE_DIR,
    )
    if input("Accept calibration bundle? (y/n) ").lower() == "y":
        DataConfig["calibration_bundle_dir"] = str(CALIBRATION_BUNDLE_DIR)
        DataConfig.save()
        print("Accepted: next runs use", CALIBRATION_BUNDLE_DIR)
    sys.exit(0)

# Per-step timing on the OPX: time between consecutive qm_debug lines, per shot.
steps = [r for r in timing_rows if r.get("kind") == "qm_debug" and not r["message"].startswith("empty atom")]
if steps:
    import collections
    durations = collections.defaultdict(list)
    for prev, cur in zip(steps, steps[1:]):
        if not cur["message"].startswith("shot start"):
            durations[f"{prev['message'].rstrip('= n')} -> {cur['message'].rstrip('= n')}"].append(
                (cur["ts_ns"] - prev["ts_ns"]) / 1e6)
    print("OPX step durations per shot (ms): median [min - max]")
    for name, d in durations.items():
        print(f"  {name:60s} {np.median(d):9.3f}  [{np.min(d):.3f} - {np.max(d):.3f}]")
    np.save(out_dir / "opx_timing.npy", np.array([(r["message"], r["value"], r["ts_ns"]) for r in steps], dtype=object))
print("Observe per-frame timing (camera grab / save / classify / plan):")
print_frame_timing(root)

data = fetch_job_result(job, TofExperiment.__name__, quarc.target("opx"), ["atom_location"])
values = np.asarray(data["atom_location"]["value"]).astype(int)
per_shot = values.size // (TofExperiment.num_shots * plan.array_len)
occ_all = values.reshape(TofExperiment.num_shots, per_shot, plan.nb_of_rows, plan.nb_of_cols)
occ = occ_all[:, 0]
np.save(out_dir / "atom_location.npy", occ)
print(f"Saved occupancy {occ.shape} to {out_dir}")
print("Loading probability per site:\n", occ.mean(0))
if SAVE_FRAMES and frames is not None:
    # Raw-counts counterpart to atom_location.npy: average just the first (loading)
    # image of each shot, not the whole frames/ folder (calibrate_atom_classifier's
    # "Average frame" below mixes every image in tof_list together).
    frame_list = np.asarray(frames).reshape(-1, *np.asarray(frames).shape[-2:])
    avg_loading_frame = frame_list[0::per_shot].mean(axis=0)
    plot_frame(avg_loading_frame, save_path=out_dir / "average_loading_frame.png", title="Average loading frame")
    print("Saved", out_dir / "average_loading_frame.png")
if per_shot > 1:
    # occ_after = occ_all[:, 1]
    occ_after = occ_all[:, -1]   # the last image: after the final sorting round (= [:, 1] for one round)
    np.save(out_dir / "atom_location_after_sort.npy", occ_after)
    if per_shot > 2:   # several rounds: keep every image's map and show how the fill grows per round
        np.save(out_dir / "atom_location_all_images.npy", occ_all)
        _tgt = np.rot90(np.array(TofExperiment.ATOM_TARGET_LOCATION), -1).astype(bool)
        print("Target fill per image (before sort, after round 1, 2, ...):",
              [round(float((occ_all[:, k].astype(bool) & _tgt).sum() / (len(occ_all) * _tgt.sum())), 3) for k in range(per_shot)])
    print("After sort, probability per site:\n", occ_after.mean(0))
    # Target is in AOD frame; on camera AOD (r, c) is classifier (c, n-1-r), i.e. rot90(-1).
    print("Expected target on camera:\n", np.rot90(np.array(TofExperiment.ATOM_TARGET_LOCATION), -1))

    # Average loading per site before / after rearrangement, camera frame, target outlined.
    import matplotlib.pyplot as plt
    target_cam = np.rot90(np.array(TofExperiment.ATOM_TARGET_LOCATION), -1)
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.5), constrained_layout=True)
    for ax, m, title in ((axes[0], occ, "before rearrangement"), (axes[1], occ_after, "after rearrangement")):
        im = ax.imshow(m.mean(0), vmin=0, vmax=1, cmap="viridis")
        ax.contour(np.arange(-1, target_cam.shape[1] + 1), np.arange(-1, target_cam.shape[0] + 1),
                   np.pad(target_cam, 1), levels=[0.5], colors="red", linewidths=1.5)   # padded: closes at the edges
        ax.set_xlim(-0.5, target_cam.shape[1] - 0.5); ax.set_ylim(target_cam.shape[0] - 0.5, -0.5)
        ax.set_title(f"{title}\nmean {m.sum((1, 2)).mean():.1f} atoms, target fill {(m * target_cam).sum() / (len(m) * target_cam.sum()):.2f}")
        ax.set_xlabel("classifier column"); ax.set_ylabel("classifier row")
    fig.colorbar(im, ax=axes, label="loading probability")
    fig.suptitle(f"{out_dir.name}  ({len(occ)} shots, red = target)")
    fig.savefig(out_dir / "loading_before_after.png", dpi=120)
    print("Saved", out_dir / "loading_before_after.png")
    plt.close(fig)   # no plt.show(): it would block the latency check below until the window is closed

    # Where the atoms are lost, round by round. The replay only knows the rebalance + single row pass.
    if TofExperiment.DO_SORT and (TofExperiment.DO_Y_PASS or TofExperiment.DO_EJECT or TofExperiment.ROW_PASSES > 1):
        print("Sort loss analysis skipped: it only replays the rebalance + a single row pass")
    elif TofExperiment.DO_SORT:
        from configuration import y_tweezer_elements
        from sort_loss_analysis import analyse_sort_loss
        try:
            # analyse_sort_loss(occ_all, TofExperiment.ATOM_TARGET_LOCATION, out_dir, plan.total_number_of_tweezers,
            #                   min(len(y_tweezer_elements), TofExperiment.RB_Y_TONES), TofExperiment.DO_REBALANCE)
            analyse_sort_loss(occ_all, TofExperiment.ATOM_TARGET_LOCATION, out_dir, plan.total_number_of_tweezers,
                              min(len(y_tweezer_elements), TofExperiment.RB_Y_TONES), TofExperiment.DO_REBALANCE,
                              TofExperiment.LANE_SORT, TofExperiment.ROW_PASS_BEFORE_REBALANCE)
        except Exception as e:   # the run's data is already saved; a failed analysis must not hide that
            print(f"WARNING: sort loss analysis failed ({type(e).__name__}: {e})")

# PNGs of the first PNG_SHOTS shots: camera frame + which sites the classifier called occupied.
# Frames come in the same order as the occupancy maps: shot 0 frame 1, shot 0 frame 2, shot 1 ...
if SAVE_FRAMES and frames is not None and PNG_SHOTS:
    frame_list = np.asarray(frames).reshape(-1, *np.asarray(frames).shape[-2:])
    n = min(len(frame_list), PNG_SHOTS * per_shot)
    plot_frames(frame_list[:n], output_dir=out_dir / "png",
                occupancies=occ_all.reshape(-1, plan.array_len)[:n],
                classifier_dir=DataConfig["calibration_bundle_dir"], camera="teledyne")

# Best-filled shot: its raw camera frames before / after the sort, plain (no occupancy markers).
# Best = most target sites filled after the sort; ties -> fewest atoms left outside the target.
if SAVE_FRAMES and frames is not None and per_shot > 1:
    import matplotlib.pyplot as plt
    target_cam = np.rot90(np.array(TofExperiment.ATOM_TARGET_LOCATION), -1).astype(bool)   # camera frame
    filled = (occ_after.astype(bool) & target_cam).sum((1, 2))
    outside = (occ_after.astype(bool) & ~target_cam).sum((1, 2))
    best = int(np.lexsort((outside, -filled))[0])
    frame_list = np.asarray(frames).reshape(-1, *np.asarray(frames).shape[-2:])
    if len(frame_list) == TofExperiment.num_shots * per_shot:   # frames in shot order: shot 0 before, after, shot 1 ...
        # pair = frame_list[best * per_shot: best * per_shot + 2]
        pair = frame_list[[best * per_shot, best * per_shot + per_shot - 1]]   # first image and last image of the shot
        vmin, vmax = np.percentile(pair, [1, 99.9])   # one brightness scale for both frames
        # Target outline in pixels: fit the trap lattice (classifier calibration, one (x, y) per site,
        # row-major) as pixel = origin + row * a_row + col * a_col, then draw the target's boundary half a
        # site outside its edge traps -- an outline, no per-atom markers.
        from matplotlib.transforms import Affine2D
        _xy = np.loadtxt(Path(DataConfig["calibration_bundle_dir"]) / "atom_map.txt")
        _n_r, _n_c = target_cam.shape
        _rc = np.c_[np.arange(len(_xy)) // _n_c, np.arange(len(_xy)) % _n_c, np.ones(len(_xy))]   # (row, col, 1) per site
        (_ar_x, _ac_x, _x0), (_ar_y, _ac_y, _y0) = np.linalg.lstsq(_rc, _xy, rcond=None)[0].T
        _site_to_px = Affine2D(np.array([[_ac_x, _ar_x, _x0], [_ac_y, _ar_y, _y0], [0, 0, 1]]))   # (col, row) -> (x, y)
        fig, axes = plt.subplots(1, 2, figsize=(10, 5.4), constrained_layout=True)
        for ax, img, title in zip(axes, pair, ("before rearrangement", "after rearrangement")):
            ax.imshow(img, cmap="gray", vmin=vmin, vmax=vmax)
            _g = np.arange(-1.5, max(_n_r, _n_c) + 0.5, 0.05)   # fine site grid: square corners on the outline
            _cell = lambda v, n: np.clip(np.round(v).astype(int), -1, n)
            _mask = np.pad(target_cam, 1)[_cell(_g, _n_r)[:, None] + 1, _cell(_g, _n_c)[None, :] + 1].astype(float)
            ax.contour(_g, _g, _mask, levels=[0.5], colors="#ff5050", linewidths=1.2,
                       transform=_site_to_px + ax.transData)
            ax.set_xlim(-0.5, img.shape[1] - 0.5); ax.set_ylim(img.shape[0] - 0.5, -0.5)
            ax.set_title(title)
            ax.axis("off")
        fig.suptitle(f"{out_dir.name}: best shot {best} of {len(filled)}, "
                     f"{filled[best]}/{target_cam.sum()} target sites filled, {outside[best]} atoms outside (red = target)")
        fig.savefig(out_dir / "best_shot.png", dpi=150)
        plt.close(fig)
        print(f"Saved {out_dir / 'best_shot.png'} (shot {best}: {filled[best]}/{target_cam.sum()} filled)")
    else:
        print(f"WARNING: best_shot.png skipped: {len(frame_list)} frames saved, expected {TofExperiment.num_shots * per_shot}")

# Chirp overshoot fix: measure the real per-segment gap from the chirp timestamps and write the
# corrected computation_latency_cc_TofExperiment (used by the next run), like 03a_end_to_end_sorting.
# if TofExperiment.DO_SORT:
# The lane row pass steps its frequency and records no chirp timestamps, so there is nothing to check.
if TofExperiment.DO_SORT and (TofExperiment.DO_EJECT or not TofExperiment.LANE_SORT):
    from amplitude_calibration import check_tweezer_computation_latency
    from configuration import segment_length, x_tweezer_elements, y_tweezer_elements
    # Only tones that appear in the program have a t_<element> stream: without the Y-pass, the row
    # rebalance uses up to REBALANCE_MAX_MOVES Y tones and the row-pass just y_tweezer_1.
    # n_y = len(y_tweezer_elements) if TofExperiment.DO_Y_PASS else (
    #     max(1, TofExperiment.REBALANCE_MAX_MOVES) if TofExperiment.DO_REBALANCE else 1)
    # Rebalance is only in the program with SORT_ROUNDS > 1 (sort_rounds); one round = row-pass only.
    # rebalance_on = TofExperiment.DO_REBALANCE and TofExperiment.SORT_ROUNDS > 1
    # n_y = len(y_tweezer_elements) if TofExperiment.DO_Y_PASS else (
    #     max(1, TofExperiment.REBALANCE_MAX_MOVES) if rebalance_on else 1)
    # Row rebalance now runs every round (also SORT_ROUNDS == 1), with up to RB_Y_TONES Y tones.
    # n_y = len(y_tweezer_elements) if TofExperiment.DO_Y_PASS else (
    #     min(len(y_tweezer_elements), TofExperiment.RB_Y_TONES) if TofExperiment.DO_REBALANCE else 1)
    # Rebalance chirps record no timestamps (timestamps=False), so only the row pass's y_tweezer_1 has a stream.
    n_y = len(y_tweezer_elements) if TofExperiment.DO_Y_PASS else 1
    played_elements = x_tweezer_elements + y_tweezer_elements[:n_y]
    try:
        timestamps = fetch_job_result(job, TofExperiment.__name__, quarc.target("opx"),
                                      [f"t_{element}" for element in played_elements])
        check_tweezer_computation_latency(None, played_elements, segment_length,
                                          x_amp_calibration, y_amp_calibration, tolerance_cc=5,
                                          file_name=TofExperiment.__name__, streams=timestamps)
    except Exception as e:   # the run's data is already saved; a failed check must not hide that
        print(f"WARNING: chirp latency check failed ({e})")

# Moved up, right after the frames are saved (a calibration run stops there):
# if CALIBRATE:
#     print("Calibrating atom classifier on this run's frames...")
#     calibrate_atom_classifier(
#         image_dir=out_dir / "frames",
#         grid_rows=DataConfig.get("grid_rows", None),
#         grid_cols=DataConfig.get("grid_cols", None),
#         output_dir=CALIBRATION_BUNDLE_DIR,
#     )
#     if input("Accept calibration bundle? (y/n) ").lower() == "y":
#         DataConfig["calibration_bundle_dir"] = str(CALIBRATION_BUNDLE_DIR)
#         DataConfig.save()
#         print("Accepted: next runs use", CALIBRATION_BUNDLE_DIR)
