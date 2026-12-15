import os
import sys
from pathlib import Path
from typing import Collection

import matplotlib.pyplot as plt
import numpy as np
import quarc
from configuration import DataConfig, TeledyneConfig

CURRENT_DIR = Path(__file__).parent


def select_grid(all_positions, image_center, a_row, a_col, *, n_rows, n_cols):
    """Pick an ``n_rows × n_cols`` block in row-major order.

    A site with no detected peak is filled from a line fit through the sites
    that were found, so one dark site does not discard the rest of the grid.
    """
    query = np.array(image_center, dtype=float)
    if n_rows % 2 == 0:
        query = query + 0.5 * a_row
    if n_cols % 2 == 0:
        query = query + 0.5 * a_col
    positions = np.asarray(all_positions, dtype=float)
    origin = positions[int(np.argmin(np.linalg.norm(positions - query, axis=1)))]
    basis = np.column_stack([np.asarray(a_row, float), np.asarray(a_col, float)])
    offset = np.linalg.solve(basis, (positions - origin).T).T
    lattice_ij = np.rint(offset).astype(int)
    for _ in range(3):
        design = np.column_stack([np.ones(len(positions)), lattice_ij])
        coef, *_ = np.linalg.lstsq(design, positions, rcond=None)
        origin, basis = coef[0], coef[1:].T
        lattice_ij = np.rint(np.linalg.solve(basis, (positions - origin).T).T).astype(int)
    predicted = origin + lattice_ij @ basis.T
    residual = np.linalg.norm(positions - predicted, axis=1)
    spacing = 0.5 * (np.linalg.norm(basis[:, 0]) + np.linalg.norm(basis[:, 1]))
    # A peak farther than this from its lattice site belongs to another cell.
    keep = residual < 0.4 * spacing
    sites = {}
    for index in np.flatnonzero(keep):
        key = (int(lattice_ij[index, 0]), int(lattice_ij[index, 1]))
        if key not in sites or residual[index] < sites[key][0]:
            sites[key] = (float(residual[index]), positions[index])

    best = None
    for row0 in range(-(n_rows - 1), 1):
        for col0 in range(-(n_cols - 1), 1):
            keys = [(row0 + row, col0 + col) for row in range(n_rows) for col in range(n_cols)]
            score = sum(key in sites for key in keys)
            center_ij = np.array([row0 + (n_rows - 1) / 2, col0 + (n_cols - 1) / 2])
            rank = (score, -float(np.linalg.norm(center_ij)))
            if best is None or rank > best[0]:
                best = (rank, keys)
    keys = best[1]

    # The neighbor-average steps drift by a few pixels at the far side of the
    # array. Refit them to the sites that were actually found.
    found = np.array([key for key in keys if key in sites])
    found_xy = np.array([sites[tuple(key)][1] for key in found])
    design = np.column_stack([np.ones(len(found)), found])
    row_coef, *_ = np.linalg.lstsq(design, found_xy[:, 0], rcond=None)
    col_coef, *_ = np.linalg.lstsq(design, found_xy[:, 1], rcond=None)

    chosen = []
    n_missing = 0
    for key in keys:
        if key in sites:
            chosen.append(sites[key][1])
        else:
            design_key = np.array([1.0, key[0], key[1]])
            chosen.append(np.array([design_key @ row_coef, design_key @ col_coef]))
            n_missing += 1
    if n_missing:
        print(f"  {n_missing} site(s) had no detection; using the fitted lattice coordinate")
    return np.rint(np.vstack(chosen)).astype(np.int32)


def refine_lattice(all_positions, image_center, a_row, a_col):
    """Refit the lattice steps on all peaks, growing outwards from the centre.

    compute_lattice_vectors can be 1-2 px off per step (seen: 15.1/13.9 px for a
    13.0 px lattice). On a 21x21 grid that puts the outer peaks one site off, so
    the fit is grown ring by ring and each ring is indexed with the better steps.
    """
    positions = np.asarray(all_positions, dtype=float)
    origin = positions[int(np.argmin(np.linalg.norm(positions - image_center, axis=1)))]
    basis = np.column_stack([a_row, a_col])
    spacing = 0.5 * (np.linalg.norm(a_row) + np.linalg.norm(a_col))
    for radius in (2.5, 4, 6, 9, 13, np.inf):   # in lattice sites
        ij = np.rint(np.linalg.solve(basis, (positions - origin).T).T)
        residual = np.linalg.norm(positions - origin - ij @ basis.T, axis=1)
        use = (np.linalg.norm(positions - origin, axis=1) < radius * spacing) & (residual < 0.3 * spacing)
        coef, *_ = np.linalg.lstsq(np.column_stack([np.ones(use.sum()), ij[use]]), positions[use], rcond=None)
        origin, basis = coef[0], coef[1:].T
        spacing = 0.5 * (np.linalg.norm(basis[:, 0]) + np.linalg.norm(basis[:, 1]))
    return basis[:, 0], basis[:, 1]


def calibrate_atom_classifier(
    image_dir,
    grid_rows=None,
    grid_cols=None,
    max_images=200,
    train_frac=0.7,
    rng_seed=42,
    reference_frame_idx=None,
    use_cropped_reference=False,
    output_dir="classical/data/calibration_bundle",
):
    from quarc_observe.calibration.bundle import CalibrationBundle, ValidationMetrics
    from quarc_observe.calibration.classifiers import (
        calibrate_matched_filter,
        calibrate_threshold,
        evaluate_classifiers,
    )
    from quarc_observe.calibration.detection import (
        compute_lattice_vectors,
        find_atom_positions,
    )
    from quarc_observe.calibration.labeling import label_atoms
    from quarc_observe.calibration.patches import crop_to_grid, extract_patches
    from quarc_observe.calibration.visualization import plot_atom_grid, plot_validation_summary

    img_path = CURRENT_DIR / Path(image_dir).expanduser()
    frames = load_frame_from_dir(img_path, max_n_frames=max_images)
    data = np.stack(frames)[:, np.newaxis, :, :] if frames[0].ndim == 2 else np.stack(frames)
    print(f"  Loaded {data.shape[0]} frames, shape per frame: {data.shape[2:]}")
    data_avg = data.mean(axis=(0, 1))
    plot_frame(data_avg, title="Average frame")
    all_positions = find_atom_positions(data_avg)
    image_center = np.array([data_avg.shape[0] / 2, data_avg.shape[1] / 2])
    a_row, a_col = compute_lattice_vectors(all_positions, image_center, nn_min_dist=10.0, nn_max_dist=100.0)
    print(f"Detected {len(all_positions)} atoms")
    print(f"Lattice: a_row={a_row}, a_col={a_col}")

    # compute_lattice_vectors can return the column step as a_row.
    a_row = np.asarray(a_row, dtype=float)
    a_col = np.asarray(a_col, dtype=float)
    if abs(a_row[1]) > abs(a_row[0]):
        a_row, a_col = a_col, a_row
    if a_row[0] < 0:
        a_row = -a_row
    if a_col[1] < 0:
        a_col = -a_col
    a_row, a_col = refine_lattice(all_positions, image_center, a_row, a_col)
    print(f"Refined lattice (fit to all atoms): a_row={a_row}, a_col={a_col}")
    spacing = int(round(0.5 * (np.linalg.norm(a_row) + np.linalg.norm(a_col))))
    # extract_patches slices with round(center ± spacing/2). An odd spacing
    # lands on .5 and comes back one pixel short.
    if spacing % 2:
        spacing += 1
    print(f"Oriented lattice: a_row={a_row}, a_col={a_col}, spacing={spacing} px")

    if grid_rows and grid_cols:
        atom_positions = select_grid(
            all_positions,
            image_center,
            a_row,
            a_col,
            n_rows=grid_rows,
            n_cols=grid_cols,
        )
        print(f"Selected {len(atom_positions)} atoms in a {grid_rows}x{grid_cols} grid")
    else:
        atom_positions = all_positions

    row_min, row_max, col_min, col_max, local_positions = crop_to_grid(atom_positions)
    print(f"Crop: [{row_min}:{row_max}, {col_min}:{col_max}] = {row_max - row_min}x{col_max - col_min} px")

    patches = extract_patches(data, atom_positions, spacing)
    print(f"Patches: {patches.shape} ({patches.nbytes / 1e6:.1f} MB)")

    labels, _seg_thr = label_atoms(patches)
    print(f"Auto-labelled from histogram: {labels.shape}, bright fraction: {labels.mean():.3f}")

    rng = np.random.default_rng(rng_seed)
    n_images = patches.shape[1]
    n_train = int(train_frac * n_images)
    img_idx = rng.permutation(n_images)
    train_idx, test_idx = img_idx[:n_train], img_idx[n_train:]
    print(f"Train/test split: {n_train}/{n_images - n_train}")

    thresh_values = calibrate_threshold(patches, train_idx)
    mf_envelopes, mf_thresholds = calibrate_matched_filter(patches, labels, train_idx)

    metrics = evaluate_classifiers(
        patches,
        labels,
        test_idx,
        thresh_values=thresh_values,
        mf_envelopes=mf_envelopes,
        mf_thresholds=mf_thresholds,
    )
    for name, acc in metrics.items():
        print(f"  {name}: {acc:.4f}")

    if reference_frame_idx is None:
        reference_frame_idx = rng.choice(n_images)
    elif not (0 <= reference_frame_idx < n_images):
        raise ValueError(f"reference_frame_idx={reference_frame_idx} out of range for n_images={n_images}")

    ref_frame = data[reference_frame_idx, 0].astype(np.float64)

    if use_cropped_reference:
        ref_uint16 = np.clip(ref_frame[row_min:row_max, col_min:col_max], 0, 65535).astype(np.uint16)
        bundle_positions = local_positions.astype(np.float64)
    else:
        ref_uint16 = np.clip(ref_frame, 0, 65535).astype(np.uint16)
        bundle_positions = atom_positions.astype(np.float64)

    print(
        f"Reference: frame {reference_frame_idx}, "
        f"{'cropped' if use_cropped_reference else 'full'} "
        f"{ref_uint16.shape[1]}x{ref_uint16.shape[0]}"
    )

    if grid_rows and grid_cols:
        grid = [grid_rows, grid_cols]
    else:
        grid = [-1.0, -1.0]
    bundle = CalibrationBundle(
        atom_positions=bundle_positions,
        reference_image=ref_uint16,
        patch_size=spacing,
        mf_envelopes=mf_envelopes,
        mf_thresholds=mf_thresholds,
        thresholds=thresh_values,
        labels=labels.ravel(),
        lattice_vectors={
            "a_row": [round(float(x), 4) for x in a_row],
            "a_col": [round(float(x), 4) for x in a_col],
            "grid": grid,
        },
        validation=ValidationMetrics(
            matched_filter_accuracy=metrics.get("matched_filter_accuracy"),
            threshold_accuracy=metrics.get("threshold_accuracy"),
            n_train=n_train,
            n_test=n_images - n_train,
        ),
        description=(f"Static calibration" + ("" if use_cropped_reference else " (full frame)")),
        source_type="static",
    )

    fig, axes = plt.subplots(1, 2, figsize=(12, 5))
    plot_atom_grid(bundle, ax=axes[0])
    plot_validation_summary(metrics, ax=axes[1])
    plt.tight_layout()
    fig.savefig(img_path.parent / "calibration_sites.png", dpi=120)   # next to frames/, in the run folder
    plt.show()
    print(bundle)

    if output_dir:
        saved = bundle.save(output_dir)
        print(f"Bundle saved to {saved}")
        print(f"Files: {[f.name for f in saved.iterdir()]}")

        loaded = CalibrationBundle.load(saved)
        print(f"\nLoaded back: {loaded}")
        assert loaded.n_atoms == bundle.n_atoms
        assert loaded.has_matched_filter == bundle.has_matched_filter
        print("Roundtrip OK")
        save_tweezer_info_txt(saved)   # readable copy of the per-tweezer numbers (the bundle files are binary)
    else:
        print("No output directory provided, skipping save and load")

    return bundle


def save_tweezer_info_txt(bundle_dir):
    """Write tweezer_info.txt into a calibration bundle: one line per tweezer site with its camera position,
    its AOD (row, col), the two classifier thresholds and how often it was bright in the calibration frames.
    Only adds this text file; the bundle's own files are not touched. Square grid assumed for the AOD columns.
    """
    from quarc_observe.calibration.bundle import CalibrationBundle

    bundle_dir = Path(bundle_dir)
    bundle = CalibrationBundle.load(bundle_dir)
    n_sites = bundle.n_atoms
    n_rows, n_cols = (int(v) for v in bundle.lattice_vectors["grid"])
    y_px, x_px = np.asarray(bundle.atom_positions, dtype=float).T   # positions are stored as (y, x) pixels
    bright_fraction = np.asarray(bundle.labels).reshape(n_sites, -1).mean(axis=1)
    acc = bundle.validation
    lines = [
        f"# Tweezer sites of {bundle_dir.name}: {n_rows} x {n_cols} grid, patch {bundle.patch_size} px",
        f"# Bundle accuracy (all sites): matched filter {acc.matched_filter_accuracy:.4f}, "
        f"threshold {acc.threshold_accuracy:.4f}",
        "# site = classifier index (row-major camera grid). AOD tweezer (aod_row, aod_col) sits at camera "
        "(cam_row, cam_col) = (aod_col, n-1-aod_row).",
        "# threshold: raw camera counts (mean over the patch, NOT normalised); occupied if the patch mean is ABOVE it.",
        "# mf_threshold: matched-filter score (arbitrary units, NOT normalised); occupied if the score is BELOW it.",
        "# bright_fraction: 0-1, share of the calibration frames this site was labelled occupied.",
        "# Load with np.loadtxt(path): every line starting with # is skipped.",
        f"#{'site':>4}{'cam_row':>9}{'cam_col':>9}{'aod_row':>9}{'aod_col':>9}{'x_px':>9}{'y_px':>9}"
        f"{'threshold':>11}{'mf_threshold':>14}{'bright_fraction':>17}",
    ]
    for site in range(n_sites):
        cam_row, cam_col = divmod(site, n_cols)
        aod_row, aod_col = n_cols - 1 - cam_col, cam_row   # classifier (c, n-1-r) <- AOD (r, c)
        lines.append(f"{site:>5}{cam_row:>9}{cam_col:>9}{aod_row:>9}{aod_col:>9}{x_px[site]:>9.2f}{y_px[site]:>9.2f}"
                     f"{bundle.thresholds[site]:>11.3f}{bundle.mf_thresholds[site]:>14.3f}{bright_fraction[site]:>17.3f}")
    out_file = bundle_dir / "tweezer_info.txt"
    out_file.write_text("\n".join(lines) + "\n")
    print(f"Per-tweezer info saved to {out_file}")
    return out_file


def plot_frame(frame, save_path=None, title=None):
    plt.figure(figsize=(6, 6))
    plt.imshow(frame, cmap="gray", origin="upper")
    plt.colorbar(label="Camera counts", shrink=0.8)
    plt.xlabel("x [pixel]")
    plt.ylabel("y [pixel]")
    if title is not None:
        plt.title(title)
    plt.tight_layout()
    if save_path is not None:
        plt.savefig(save_path)
        plt.close()
    else:
        plt.show()


def default_output_dir(file) -> Path:
    """``data_local/YYYYMMDD/HHMMSS_<script>/`` for one run.

    Calibration and synthetic datasets stay under ``classical/data``.
    """
    from datetime import datetime

    now = datetime.now()
    return CURRENT_DIR / "data_local" / now.strftime("%Y%m%d") / f"{now.strftime('%H%M%S')}_{Path(file).stem}"


def parse_capture_args(description, output_dir, configure=None):
    """Parse the shared capture flags, then any script-specific ones.

    `configure`, when given, is called with the `ArgumentParser` after the shared flags are
    registered and before parsing. A script adds its own flags or overrides a default there::

        parse_capture_args(__doc__, default_output_dir(__file__), lambda p: p.set_defaults(opx="cs"))
    """
    import argparse

    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("camera", choices=("mock", "teledyne"), nargs="?", default="mock")
    parser.add_argument("--opc", default="opc")
    parser.add_argument("--opx", default="opx")
    parser.add_argument("--output_dir", type=Path, default=output_dir)
    parser.add_argument("--frames", type=int, default=1, help="number of frames to capture")
    parser.add_argument("--interval", type=float, default=0.2, help="seconds between frames")
    if configure is not None:
        configure(parser)

    if "ipykernel" in sys.modules:  # to avoid kernel restart on argument changes
        return parser.parse_args([])
    return parser.parse_args()


def camera_config(name: str):
    from quarc_observe import MockCameraConfig
    from quarc_observe import TeledyneConfig as TeledyneCameraConfig
    from quarc_observe.calibration import DEPLOY_REFERENCE_IMAGE

    if name == "teledyne":
        return TeledyneCameraConfig(**TeledyneConfig)
    elif name == "mock":
        frame_dir = Path(DataConfig["calibration_frames_dir"])
        frames, frame_paths = load_frame_from_dir(frame_dir, max_n_frames=1, return_path=True, randomized=True)
        frame = frames[0]
        frame_path = frame_paths[0]
        raw_file = frame_path.with_suffix(".raw")
        if not raw_file.exists():
            np.ascontiguousarray(frame, dtype=np.uint16).ravel().tofile(raw_file)
            print(f"Saving frame to {raw_file}")
        return MockCameraConfig(
            width=frame.shape[1],
            height=frame.shape[0],
            image_path=str(frame_dir / raw_file.name),
        )
    elif name == "mock_remote":
        return MockCameraConfig(image_path=DEPLOY_REFERENCE_IMAGE)
    else:
        raise ValueError(f"Invalid camera name: {name}")


def frame_as_array(client, camera_index: int = 0):
    """Last captured frame as ``(height, width)`` — shm mmap locally, ``pixels()`` otherwise."""
    from quarc_observe import last_frame

    return last_frame(client, camera_index)


def capture_frames_async(job, count, instance="Observe", camera_index=0, timeout=90.0, poll=0.02,
                         allow_missing=False):
    """Collect `count` readouts' frames from a running job, on a background thread.

    Starts polling immediately and returns a `concurrent.futures.Future` of a list of
    frames in readout order — call `.result()` whenever you need them, including after
    `job.wait()`; the poll loop runs concurrently with it instead of blocking ahead of it.

    Observe only keeps the latest frame, so a readout that outpaces detection raises
    instead of silently returning the wrong frame. Detection (``frame_info()``, cheap)
    and pixel-pulling (``last_frame()``'s remote ``pixels()`` stream, which can take
    seconds — much longer than the gap between readouts) are decoupled: each frame's
    pull runs on its own worker as soon as it's detected, so a slow pull for frame N
    never blocks noticing frame N+1 land. gRPC multiplexes concurrent calls over one
    channel fine, so all pulls share the single connected client.

    With ``allow_missing=True`` a frame that is skipped or overwritten comes back as ``None``
    (and is counted in a printed note) instead of failing the whole capture.
    """
    import time
    from concurrent.futures import ThreadPoolExecutor

    from quarc_observe import last_frame

    def _pull(client, idx):
        frame = last_frame(client, camera_index)
        after = client.frame_info(camera_index).iteration
        if after != idx:
            raise RuntimeError(f"frame {idx} was overwritten by frame {after} while its pixels were being pulled")
        return frame

    def _collect():
        client = job.connect(instance)
        with ThreadPoolExecutor(max_workers=count) as pull_pool:
            pulls = {}
            deadline = time.monotonic() + timeout
            seen = -1
            while len(pulls) < count:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"only {len(pulls)}/{count} frames detected within {timeout}s")
                if job.status.trigger_error:
                    raise RuntimeError(job.status.trigger_error)
                try:
                    current = client.frame_info(camera_index).iteration
                except Exception:
                    current = -1  # frame_info raises until the first readout completes
                if current > seen:
                    if current - seen > 1:
                        if not allow_missing:
                            raise RuntimeError(f"frame {seen + 1} was overwritten by frame {current} before it was read")
                        for skipped in range(seen + 1, min(current, count)):
                            pulls[skipped] = None   # never seen: Observe already holds a later frame
                    if current < count:
                        pulls[current] = pull_pool.submit(_pull, client, current)
                    seen = current
                else:
                    time.sleep(poll)
            if not allow_missing:
                return [pulls[i].result(timeout=timeout) for i in range(count)]
            frames, missing = [], []
            for i in range(count):
                try:
                    frames.append(pulls[i].result(timeout=timeout) if pulls[i] is not None else None)
                except Exception:
                    frames.append(None)
                if frames[-1] is None:
                    missing.append(i)
            if missing:
                print(f"NOTE: {len(missing)}/{count} frames missing (e.g. frame {missing[0]})")
            return frames

    pool = ThreadPoolExecutor(max_workers=1)
    future = pool.submit(_collect)
    future.add_done_callback(lambda _: pool.shutdown(wait=False))
    return future


def print_frame_timing(root: Path) -> None:
    """Print per-frame latency from the newest Observe log under `root`."""
    from quarc_observe.latency import parse_observe_log

    logs = list((root / ".quarc" / "build" / ".qmctl" / "logs").glob("*/Observe.log"))
    if not logs:
        return
    frames = parse_observe_log(max(logs, key=lambda path: path.stat().st_mtime).read_text())
    for frame_timing in frames:
        print(
            f"  frame {frame_timing['iteration']}: grab={frame_timing['grab']}µs "
            f"save={frame_timing['save']}µs classify={frame_timing['classify']}µs "
            f"plan={frame_timing['plan']}µs total={frame_timing['total']}µs "
            f"actions={frame_timing['actions']}"
        )


def print_qua_timing(job, timeout: float = 10.0) -> None:
    """Wait for `job`'s FPGA timeline to drain, then print its qm_debug records tab-separated.

    Requires the job to have been run with `debug=quarc.Debug(level=..., timing=True)` —
    otherwise there is nothing to drain and this prints nothing. Call it before `job.stop()`.
    """
    import time

    deadline = time.monotonic() + timeout
    rows: list[dict] = []
    while time.monotonic() < deadline:
        records = job.timing()
        rows = [row for group in records.values() for row in group] if isinstance(records, dict) else records
        if any(row.get("kind") == "call" for row in rows):
            break
        time.sleep(0.1)

    records = [row for row in rows if row.get("kind") == "qm_debug"]
    if not records:
        return
    from rich.console import Console
    from rich.table import Table

    table = Table(*records[0])
    for row in records:
        table.add_row(*(str(value) for value in row.values()))
    Console().print(table)


def _frame_list(frames):
    frames = np.asarray(frames)
    if frames.ndim == 2:
        return [frames]
    if frames.ndim == 3:
        return list(frames)
    raise ValueError(f"expected a frame (H, W) or a stack (N, H, W), got shape {frames.shape}")


def capture_frames(camera, target, n_frames=1, interval=0.2, root=None):
    """Grab frames from Observe over gRPC, with no OPX in the graph.

    Returns one `(H, W)` array when `n_frames` is 1, otherwise `(N, H, W)`.
    """
    import time

    import quarc
    from quarc_observe import MockClassifierConfig, NoOpPlannerConfig, Observe, ObserveModuleConfig

    if root is None:
        root = CURRENT_DIR

    quarc.build(root)
    observe = quarc.module(
        Observe,
        target=target,
        transport=quarc.Transport.GRPC,
        config=ObserveModuleConfig(
            camera_config=camera_config(camera),
            classifier_config=MockClassifierConfig(),
            planner_config=NoOpPlannerConfig(),
            enable_latency_tracking=True,
        ),
    )
    frames = []
    with quarc.run(observe, root=root) as client:
        for i in range(1, n_frames + 1):
            client.arm()
            client.start_readout().result()
            frames.append(frame_as_array(client))
            if i != n_frames:
                time.sleep(interval)

    print_frame_timing(root)
    stacked = np.stack(frames)
    return stacked[0] if n_frames == 1 else stacked


def calibration_patch_size(calibration_dir):
    """``patch_size`` recorded in a bundle's ``manifest.json``.

    ``MatchedFilterConfig``/``ThresholdConfig`` default to ``patch_size=8``
    (the committed reference bundle's patch size) when it is not passed
    explicitly, which silently mismatches any bundle calibrated with a
    different lattice spacing and makes Observe reject its own files at
    startup with a calibration-file-size error.
    """
    import json

    manifest_path = CURRENT_DIR / Path(calibration_dir) / "manifest.json"
    with open(manifest_path) as f:
        manifest = json.load(f)
    return int(manifest["geometry"]["patch_size"])


def classify_frames(frames, classifier_dir):
    """Per-atom occupancy for each frame in `frames`.

    One frame returns `(n_atoms,)`. A stack returns `(N, n_atoms)`.
    """
    from quarc_observe.calibration import CalibrationBundle
    from quarc_observe.calibration.classifiers import classify_frame_threshold

    bundle = CalibrationBundle.load(CURRENT_DIR / classifier_dir)
    occupancies = np.stack([classify_frame_threshold(frame, bundle) for frame in _frame_list(frames)])
    return occupancies[0] if np.asarray(frames).ndim == 2 else occupancies


def _load_npy_frame(path):
    return np.load(path).astype(np.uint16)


def _load_raw_frame(path):
    return np.fromfile(path, dtype=np.uint16)


def _load_tiff_frame(path):
    from PIL import Image

    return np.array(Image.open(path)).astype(np.uint16)


# The only list of frame formats. ``load_frame`` dispatches on these keys, and
# ``load_frame_from_dir`` accepts a file only when its suffix is one of them.
FRAME_LOADERS = {
    ".npy": _load_npy_frame,
    ".raw": _load_raw_frame,
    ".tiff": _load_tiff_frame,
}


def load_frame(path):
    """Load one camera frame as ``(height, width)``.

    ``.npy`` is the array itself. ``.raw`` is that array flattened, ``uint16``,
    reshaped with ``frame_height`` and ``frame_width`` from ``DATA_CONFIG.json``.
    ``.tiff`` is read with Pillow and cast to ``uint16``.
    """

    path = Path(path)
    loader = FRAME_LOADERS.get(path.suffix)
    if loader is None:
        extensions = ", ".join(FRAME_LOADERS)
        raise ValueError(f"expected a frame with extension {extensions}, got {path}")
    frame = loader(path)
    if frame.ndim == 1:
        height = int(DataConfig["frame_height"])
        width = int(DataConfig["frame_width"])
        if frame.size != height * width:
            raise ValueError(f"{path} has {frame.size} pixels, DATA_CONFIG frame is {height}x{width}")
        frame = frame.reshape(height, width)
    return frame


def load_frame_from_dir(frame_dir, max_n_frames=100, return_path=False, randomized=False):
    """Load frames from a directory.

    `dir` is the directory to load frames from.
    `max_n_frames` is the maximum number of frames to load.
    """
    import random

    frame_list = []
    frame_path_list = []
    frame_dir = Path(frame_dir)
    frame_files = [file for file in frame_dir.glob("*.*") if file.suffix in FRAME_LOADERS]

    if randomized:
        random.shuffle(frame_files)
    for file in frame_files[:max_n_frames]:
        frame = load_frame(file)
        frame_list.append(frame)
        frame_path_list.append(file)

    print(f"Loaded {len(frame_list)} frames from {frame_dir}")
    if return_path:
        return frame_list, frame_path_list
    else:
        return frame_list


def save_frames(frames, output_dir):
    """Write each frame as a flat ``uint16`` ``frame_XXXX.raw``.

    Records ``frame_height`` and ``frame_width`` in ``DATA_CONFIG.json``.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    frame_list = _frame_list(frames)
    for i, frame in enumerate(frame_list, start=1):
        raw_path = output_dir / f"frame_{i:04d}.raw"
        np.ascontiguousarray(frame, dtype=np.uint16).ravel().tofile(raw_path)
        print(f"Saved frame {i:04d} to {raw_path}")
    height, width = np.asarray(frame_list[0]).shape
    DataConfig["frame_height"] = int(height)
    DataConfig["frame_width"] = int(width)
    DataConfig.save()
    return output_dir


def plot_frames(frames, output_dir=None, occupancies=None, classifier_dir=None, camera=""):
    """Plot each frame, or an occupancy overlay when `occupancies` is given.

    Pass `output_dir` to write `observe_capture_XXXX.png`. Otherwise each figure is shown.
    `classifier_dir` loads the bundle the overlay draws atom positions from.
    """
    frame_list = _frame_list(frames)
    if occupancies is None:
        occupancy_list = [None] * len(frame_list)
        bundle = None
    else:
        occupancies = np.asarray(occupancies)
        occupancy_list = [occupancies] if occupancies.ndim == 1 else list(occupancies)
        if len(occupancy_list) != len(frame_list):
            raise ValueError("occupancies must have one row per frame")
        if classifier_dir is None:
            raise ValueError("classifier_dir is required to overlay occupancy")
        from quarc_observe.calibration import CalibrationBundle
        from quarc_observe.calibration.visualization import plot_occupancy_overlay

        bundle = CalibrationBundle.load(CURRENT_DIR / classifier_dir)

    if output_dir is not None:
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

    title = f"{camera} capture" if camera else None
    for i, (frame, occupancy) in enumerate(zip(frame_list, occupancy_list, strict=True), start=1):
        path = None if output_dir is None else output_dir / f"observe_capture_{i:04d}.png"
        if occupancy is None:
            plot_frame(frame, save_path=path, title=title)
        else:
            plot_occupancy_overlay(frame, bundle, occupancy, title=title or "Occupancy overlay")
            if path is None:
                plt.show()
            else:
                plt.gcf().savefig(path, dpi=150)
                plt.close()
        if path is not None:
            print(f"Saved frame {i:04d} to {path}")


def plot_occupation_transfer(frame_init, frame_final, occ_mat_init, occ_mat_final):
    """Plot captured frames alongside occupancy matrices for an occupation-transfer run.

    `occ_mat_init`/`occ_mat_final` may be flat or already shaped to the grid — both are
    reshaped to `(DataConfig["grid_rows"], DataConfig["grid_cols"])`. The final occupancy
    is compared against `DataConfig["atom_target_location"]`.
    """
    from matplotlib.colors import ListedColormap

    grid_shape = (DataConfig["grid_rows"], DataConfig["grid_cols"])
    occ_mat_init = np.asarray(occ_mat_init).reshape(grid_shape)
    occ_mat_final = np.asarray(occ_mat_final).reshape(grid_shape)
    occ_mat_target = np.array(DataConfig["atom_target_location"]).reshape(grid_shape)

    fig, ax = plt.subplots(nrows=2, ncols=2)
    ax[0, 0].imshow(frame_init, cmap="binary_r")
    ax[0, 0].set_title("Initial captured frame")
    ax[0, 1].pcolormesh(occ_mat_init, cmap="binary_r", edgecolors="gray", linewidth=0.5, vmin=0, vmax=1)
    ax[0, 1].invert_yaxis()
    ax[0, 1].set_aspect("equal")
    ax[0, 1].set_title("Classified occupation matrix")
    ax[1, 0].imshow(frame_final, cmap="binary_r")
    ax[1, 0].set_title("Final captured frame")
    agreement_occ_mat = np.zeros(occ_mat_target.shape, dtype=int)
    agreement_occ_mat[(occ_mat_target == 1) & (occ_mat_final == 1)] = 1
    agreement_occ_mat[(occ_mat_target == 1) & (occ_mat_final == 0)] = 2
    agreement_occ_mat[(occ_mat_target == 0) & (occ_mat_final == 1)] = 3
    ax[1, 1].pcolormesh(
        agreement_occ_mat,
        cmap=ListedColormap(["black", "white", "red", "blue"]),
        vmin=agreement_occ_mat.min() - 0.5,
        vmax=agreement_occ_mat.max() + 0.5,
        edgecolors="gray",
        linewidth=0.5,
    )
    ax[1, 1].invert_yaxis()
    ax[1, 1].set_aspect("equal")
    ax[1, 1].set_title("Final vs target")
    plt.tight_layout()
    plt.show()


def plot_sorting_camera_frames(frame_init, frame_final, occ_mat_init, occ_mat_final, save_path=None):
    """Plot captured camera frames + classified occupancy, before and after a sort.

    Mirrors `plot_occupation_transfer`'s layout (raw frame next to its classified occupancy
    matrix) but for both ends of the sort. Unlike occupation-transfer, atom sorting's target
    lives on the tweezer-frequency grid (see `readout_analysis.plot_atom_sorting_results`),
    not the camera pixel grid, so there is no fixed `DataConfig` target overlay here.
    """
    grid_shape = (DataConfig["grid_rows"], DataConfig["grid_cols"])
    occ_mat_init = np.asarray(occ_mat_init).reshape(grid_shape)
    occ_mat_final = np.asarray(occ_mat_final).reshape(grid_shape)

    fig, ax = plt.subplots(nrows=2, ncols=2)
    ax[0, 0].imshow(frame_init, cmap="binary_r")
    ax[0, 0].set_title("Initial captured frame")
    ax[0, 1].pcolormesh(occ_mat_init, cmap="binary_r", edgecolors="gray", linewidth=0.5, vmin=0, vmax=1)
    ax[0, 1].invert_yaxis()
    ax[0, 1].set_aspect("equal")
    ax[0, 1].set_title("Initial classified occupation")
    ax[1, 0].imshow(frame_final, cmap="binary_r")
    ax[1, 0].set_title("Final captured frame")
    ax[1, 1].pcolormesh(occ_mat_final, cmap="binary_r", edgecolors="gray", linewidth=0.5, vmin=0, vmax=1)
    ax[1, 1].invert_yaxis()
    ax[1, 1].set_aspect("equal")
    ax[1, 1].set_title("Final classified occupation")
    plt.tight_layout()
    if save_path is not None:
        fig.savefig(str(save_path), dpi=150)
        print(f"Saved camera before/after figure to {save_path}")
    plt.show()


def get_raw_qm_job(
    quarc_job: quarc.Job,
    module_name: str,
    target: quarc._targets.NamedQmTarget,
):
    """The underlying `qm.Job` behind a `quarc_job`'s deployed module.

    Needed whenever post-run analysis uses the plain `qm-qua` SDK directly (ADC/result-handle
    helpers in `readout_analysis.py`, `amplitude_calibration.check_tweezer_computation_latency`)
    instead of `fetch_job_result`'s narrower "just these streams" fetch.
    """
    import re

    from qm import QuantumMachinesManager

    match = re.search(r"Job id:\s*(\S+)", quarc_job.logs()[module_name])
    job_id = match.group(1)
    qmm = QuantumMachinesManager(host=target.host, cluster_name=target.cluster_name)
    return qmm.get_job(job_id)


def fetch_job_result(
    quarc_job: quarc.Job,
    module_name: str,
    target: quarc._targets.NamedQmTarget,
    stream_names: Collection[str],
) -> dict:
    import re

    from qm import QuantumMachinesManager

    try:
        match = re.search(r"Job id:\s*(\S+)", quarc_job.logs()[module_name])
        job_id = match.group(1)
    except Exception as e:
        print(f"Error fetching job result: {e}")

    qmm = QuantumMachinesManager(
        host=target.host,
        cluster_name=target.cluster_name,
    )
    job = qmm.get_job(job_id)
    return job.result_handles.fetch_results(stream_names=stream_names)
