"""Delegates to the supported QM launcher; hardware imports are deferred."""

import importlib
import inspect
import math
from pathlib import Path
import time

from .contracts import ShellError
from ._files import inventory, read_json


def require(condition, message, code="configuration_error", stage="setup"):
    if not condition:
        raise ShellError(code, stage, message)


def resolve_bundle(work, configured):
    return (work / configured).resolve() if configured else None


class ObservedFuture:
    def __init__(self, future, session):
        self.future, self.session = future, session

    def result(self, *args, **kwargs):
        try:
            frames = self.future.result(*args, **kwargs)
        except BaseException:
            self.session.report["configuration"]["capture"] = {"complete": False, "missing_indices": None}
            raise
        missing = [i for i, frame in enumerate(frames) if frame is None]
        self.session.capture_info = {"count": len(frames), "missing_indices": missing, "complete": not missing}
        self.session.report["configuration"]["capture"] = self.session.capture_info
        return frames

    def __getattr__(self, name):
        return getattr(self.future, name)


class ObservedJob:
    def __init__(self, job, session):
        self.job, self.session = job, session

    def wait(self, *args, **kwargs):
        value = self.job.wait(*args, **kwargs)
        require(not self.job.status.trigger_error, str(self.job.status.trigger_error), "execution_error", "execution")
        self.session.job_completed = True
        return value

    def stop(self):
        value = self.job.stop()
        self.session.job_stopped = True
        return value

    def __getattr__(self, name):
        return getattr(self.job, name)


class Experiment:
    """Mix-in for run-scoped state and the six launcher call delegates."""

    def init_experiment(self):
        self.job = None
        self.deploy_attempted = self.job_completed = self.job_stopped = False
        self.artiq_attempted = self.artiq_finished = False
        self.rid = None
        self.capture_info = None
        self.calibration_bundle = None
        self.acceptance_answered = False
        self.artiq_calls = 0
        self.namespace = None

    def preflight(self):
        for relative in ["classical", "tools"]:
            path = self.work / relative
            require(path.is_dir(), f"Missing Observe {relative} destination: {path}", "missing_path")
            self.report["configuration"][relative] = str(path.resolve())
        for name in ["yaml", "numpy", "matplotlib", "dotenv", "quarc", "quarc_observe", "qm", "sipyco", "qualang_tools", "PIL", "grpc", "requests"]:
            try:
                importlib.import_module(name)
            except ImportError as error:
                raise ShellError("missing_dependency", "setup", f"Cannot import {name} with the selected Python: {error}") from error
        import yaml
        data = read_json(self.data_path)
        camera = read_json(self.camera_path)
        self.yaml_data = yaml.safe_load(self.yaml_path.read_text())
        require(data.get("grid_rows") == 21 and data.get("grid_cols") == 21, "Expected a 21×21 grid.")
        target = data.get("atom_target_location")
        expected = [[int(7 <= r <= 13 and 7 <= c <= 13) for c in range(21)] for r in range(21)]
        require(target == expected, "Expected a centered filled 7×7 target in the 21×21 grid.")
        for key in ["tweezer_column_location", "tweezer_row_location"]:
            values = data.get(key)
            require(isinstance(values, list) and len(values) == 21 and all(type(x) in (int, float) and math.isfinite(x) for x in values), f"Invalid {key}.")
        require(self.yaml_data.get("trigger", {}).get("wait_for_opx") is True, "wait_for_opx must be true.")
        times = self.yaml_data.get("scan", {}).get("tof_list")
        require(isinstance(times, list) and len(times) >= 2 and all(type(t) in (int, float) and math.isfinite(t) and t >= 0 for t in times), "tof_list needs at least two finite, nonnegative image times.")
        exposure = self.yaml_data["imaging"]["cam_exposure"]
        delay = self.yaml_data["imaging"]["cam_delay"]
        cooling = self.yaml_data["tweezer"]["mot_cooling_duration"]
        require(all(type(x) in (int, float) and math.isfinite(x) and x >= 0 for x in (exposure, delay, cooling)) and exposure > 0, "Invalid imaging/cooling durations.")
        require(all(b - a >= exposure + delay + cooling for a, b in zip(times, times[1:])), "tof_list gaps do not fit exposure, camera delay, and cooling.")
        require(math.isclose(camera.get("exposure_us", -1) * 1e-6, exposure, rel_tol=1e-8), "Camera and ARTIQ exposure settings disagree.")
        require(camera.get("software_trigger") is False, "The integrated experiment requires hardware camera triggers.")
        self.image_count = len(times)
        self.previous_bundle = resolve_bundle(self.work, data.get("calibration_bundle_dir"))
        self.bundle_output = (self.work / "classical/data/shell_calibrations" / self.request.run_id).resolve()
        if self.request.mode == "calibration":
            require(not self.bundle_output.exists(), f"Calibration destination already exists: {self.bundle_output}", "run_conflict")
        else:
            require(self.previous_bundle is not None and self.previous_bundle.is_dir(), f"Missing classifier bundle: {self.previous_bundle}", "missing_path")
            self.load_bundle(self.previous_bundle)
            self.report["configuration"]["bundle_inventory"] = inventory(self.previous_bundle)
        self.result.update(geometry={"rows": 21, "columns": 21}, target={"rows": 7, "columns": 7, "sites": 49})
        self.report["configuration"].update(
            geometry_json=str(self.data_path), camera_json=str(self.camera_path),
            shared_yaml=str(self.yaml_path), selected_bundle=str(self.previous_bundle) if self.previous_bundle else None,
            coordinate_convention="AOD (r,c) -> classifier (c,20-r)", image_count=self.image_count,
            calibration_destination=str(self.bundle_output),
        )
        self.result["warnings"].append("ARTIQ master checkout and Observe camera driver operation require lab validation; host imports do not verify them.")
        self.check_registry()

    def check_registry(self):
        import yaml
        registry = yaml.safe_load((self.settings.lab_checkout / "experiments/runners/experiments.yaml").read_text())
        entry = registry.get("tof_tweezer", {})
        require(entry.get("file") == "scripts/tof_tweezer_sequence.py" and entry.get("class") == "TOFTweezerSequence"
                and entry.get("params") == "experiments/tof_tweezer/tof_tweezer_sequence.yaml", "Unexpected ARTIQ experiment registry mapping.")

    def load_bundle(self, path):
        from quarc_observe.calibration.bundle import CalibrationBundle
        bundle = CalibrationBundle.load(path)
        require(bundle.n_atoms == 441 and bundle.has_matched_filter, "Bundle must contain a matched-filter classifier for 441 sites.")
        camera = read_json(self.camera_path)
        require(tuple(bundle.reference_image.shape) == (camera["roi_rows"], camera["roi_cols"]), "Bundle reference image and camera ROI disagree.")
        grid = bundle.lattice_vectors.get("grid") if isinstance(bundle.lattice_vectors, dict) else None
        require(grid is not None and list(grid) == [21, 21], "Bundle does not identify a 21×21 calibrated grid.")
        require((path / "manifest.json").is_file() and (path / "atom_map.txt").is_file(), "Bundle manifest/site map is missing.", "missing_path")
        return bundle

    def check_shots(self):
        import yaml
        value = yaml.safe_load(self.yaml_path.read_text())["scan"]["num_shots"]
        require(type(value) is int and value == self.request.shots, "Shared shot count changed before deployment/submission.")
        require(self.yaml_path.read_bytes() == self.transaction.temporary, "Shared YAML changed during this invocation.")

    def deploy(self, original, *args, **kwargs):
        self.check_shots()
        from ._bridge import check_sources
        check_sources(self.settings.qm_checkout, self.settings.lab_checkout)
        cls = self.namespace["TofExperiment"]
        require(cls.num_shots == self.request.shots and cls.DO_SORT == (self.request.mode == "rearrangement"), "Effective OPX mode/shots do not match the request.")
        require(self.namespace["FRAMES_PER_SHOT"] == self.image_count and cls.SORT_ROUNDS == self.image_count - 1, "OPX/ARTIQ image-round count mismatch.")
        require(self.namespace["plan"].nb_of_rows == 21 and self.namespace["plan"].nb_of_cols == 21, "Effective OPX grid mismatch.")
        expected_target = [[int(7 <= r <= 13 and 7 <= c <= 13) for c in range(21)] for r in range(21)]
        require(self.namespace["plan"].atom_target_list == expected_target, "Effective OPX target mismatch.")
        self.deploy_attempted = True
        self.update_journal("deploying")
        self.job = ObservedJob(original(*args, **kwargs), self)
        return self.job

    def artiq(self, runner_module):
        self.check_shots()
        require(self.job is not None and self.artiq_calls == 0, "ARTIQ must be submitted once after Quarc deployment.")
        import artiq_submit
        original_submit = artiq_submit.submit
        outcome = {"calls": 0, "error": None}
        session = self

        def submit(*args, **kwargs):
            require(not session.artiq_attempted, "Duplicate ARTIQ submission.")
            session.artiq_attempted = True
            session.update_journal("submitting_artiq")
            rid = original_submit(*args, **kwargs)
            session.rid = rid
            session.update_journal("artiq_submitted")
            return rid

        real = runner_module.ARTIQScheduler()
        entry = real.registry.get("tof_tweezer", {})
        require(entry.get("file") == "scripts/tof_tweezer_sequence.py", "Unexpected ARTIQ submission target.")

        class Scheduler:
            def run(self, name, **kwargs):
                outcome["calls"] += 1
                try:
                    session.check_shots()
                    require(name == "tof_tweezer" and Path(kwargs["params"]).resolve() == session.yaml_path.resolve()
                            and kwargs.get("wait") is True and outcome["calls"] == 1, "Unexpected ARTIQ runner arguments.")
                    value = real.run(name, **kwargs)
                    session.artiq_finished = True
                    return value
                except BaseException as error:
                    outcome["error"] = error
                    raise

        artiq_submit.submit = submit
        try:
            self.artiq_calls += 1
            runner_module.run(yaml_path=str(self.yaml_path), scheduler=Scheduler())
        finally:
            artiq_submit.submit = original_submit
        if outcome["error"] is not None:
            raise ShellError("execution_error", "execution", f"ARTIQ runner failed: {outcome['error']}") from outcome["error"]
        require(outcome["calls"] == 1 and self.rid is not None and self.artiq_finished, "ARTIQ runner returned without a confirmed submission/wait.", "execution_error", "execution")
        self.report["configuration"]["artiq_rid"] = self.rid

    def capture(self, original, *args, **kwargs):
        if self.request.mode == "calibration":
            kwargs["allow_missing"] = False
        return ObservedFuture(original(*args, **kwargs), self)

    def output(self, original, *args, **kwargs):
        return self.output_dir

    def calibrate(self, original, *args, **kwargs):
        require(self.capture_info is not None and self.capture_info["complete"]
                and self.capture_info["count"] == self.request.shots * self.image_count,
                "Calibration requires the complete genuine-frame capture.", "output_error", "collection")
        require(Path(kwargs["output_dir"]).resolve() == self.bundle_output and not self.bundle_output.exists(), "Refusing to overwrite a calibration bundle.")
        bundle = original(*args, **kwargs)
        self.calibration_bundle = self.load_bundle(self.bundle_output)
        self.report["configuration"]["produced_bundle_inventory"] = inventory(self.bundle_output)
        validation = getattr(bundle, "validation", None)
        self.report["configuration"]["classifier_metrics"] = validation.model_dump(mode="json") if hasattr(validation, "model_dump") else str(validation)
        self.report["configuration"]["calibration_max_images"] = inspect.signature(original).parameters["max_images"].default
        n_train, n_test = getattr(validation, "n_train", None), getattr(validation, "n_test", None)
        self.report["configuration"]["calibration_images_used"] = n_train + n_test if n_train is not None and n_test is not None else None
        return bundle

    def accept(self, prompt):
        require(prompt == "Accept calibration bundle? (y/n) " and self.calibration_bundle is not None, "Unexpected or premature calibration acceptance.")
        self.acceptance_answered = True
        return "y" if self.request.accept_calibration else "n"

    def collect(self):
        import numpy as np
        require(self.job_completed and self.artiq_finished, "Workflow completion was not observed.", "execution_error", "collection")
        if self.capture_info and self.capture_info["missing_indices"]:
            self.result["warnings"].append(f"Missing/blank replacement image indices: {self.capture_info['missing_indices']}")
        if self.request.mode == "calibration":
            require(self.calibration_bundle is not None and self.acceptance_answered, "Calibration did not finish.", "output_error", "collection")
            self.result["completed_shots"] = self.capture_info["count"] // self.image_count
            self.artifact("classifier_bundle", self.bundle_output)
        else:
            for kind, name in [("occupation_before", "atom_location.npy"), ("occupation_after", "atom_location_after_sort.npy")]:
                path = self.output_dir / name
                values = self.read_array(path)
                require(values.shape == (self.request.shots, 21, 21) and np.isin(values, [0, 1]).all(), f"Invalid measured occupation output: {path}", "output_error", "collection")
                self.artifact(kind, path)
            self.result["completed_shots"] = self.request.shots
            all_images = self.output_dir / "atom_location_all_images.npy"
            if all_images.exists():
                values = self.read_array(all_images)
                require(values.shape == (self.request.shots, self.image_count, 21, 21) and np.isin(values, [0, 1]).all(), "Invalid all-image occupation data.", "output_error", "collection")
                self.artifact("occupation_all_images", all_images)
        for kind, name in [("frames", "frames"), ("timing", "opx_timing.npy")]:
            if (self.output_dir / name).exists():
                self.artifact(kind, self.output_dir / name)
            else:
                self.result["warnings"].append(f"Optional {kind} export unavailable.")
        for path in sorted(self.output_dir.glob("*.png")):
            self.artifact("plots", path)

    @staticmethod
    def read_array(path):
        import numpy as np
        try:
            return np.load(path, allow_pickle=False)
        except (OSError, ValueError) as error:
            raise ShellError("output_error", "collection", f"Cannot read required output {path}: {error}") from error

    def partial_outputs(self):
        """Keep existing paths after failure without claiming output validity."""
        if not hasattr(self, "output_dir"):
            return
        for kind, name in [("occupation_before", "atom_location.npy"), ("occupation_after", "atom_location_after_sort.npy"),
                           ("occupation_all_images", "atom_location_all_images.npy"), ("frames", "frames"), ("timing", "opx_timing.npy")]:
            self.artifact(kind, self.output_dir / name)
        for path in sorted(self.output_dir.glob("*.png")):
            self.artifact("plots", path)

    def artifact(self, kind, path):
        if path.exists() and not any(x["path"] == str(path) for x in self.result["artifacts"]):
            self.result["artifacts"].append({"kind": kind, "path": str(path)})

    def calibration_outcome(self):
        if self.request.mode != "calibration":
            return
        active = resolve_bundle(self.work, read_json(self.data_path).get("calibration_bundle_dir"))
        selected = active == self.bundle_output
        self.result["calibration"] = {
            "accept_requested": self.request.accept_calibration,
            "produced_bundle_path": str(self.bundle_output) if self.bundle_output.exists() else None,
            "selected_for_future_runs": selected,
            "previous_bundle_path": str(self.previous_bundle) if self.previous_bundle else None,
            "active_bundle_path": str(active) if active else None,
        }
        if self.bundle_output.exists():
            self.artifact("classifier_bundle", self.bundle_output)
        if self.calibration_bundle is not None:
            require(selected == self.request.accept_calibration and (selected or active == self.previous_bundle), "Calibration bundle selection does not match the request.", "output_error", "collection")

    def settle_hardware(self):
        """Confirm known jobs have ended; never infer this from a Python exit."""
        problems = []
        if self.job and not self.job_stopped:
            try:
                self.job.stop()
            except Exception as error:
                problems.append(f"Quarc stop failed: {error}")
        if self.artiq_attempted and not self.artiq_finished:
            try:
                require(self.rid is not None, "ARTIQ submission outcome is unknown; operator recovery required.", "cleanup_error", "cleanup")
                import yaml
                from sipyco.pc_rpc import Client
                cfg = yaml.safe_load((self.settings.lab_checkout / "experiments/runners/launcher_config.yaml").read_text())
                client = Client(cfg["master_host"], cfg["schedule_port"], "schedule")
                try:
                    if self.rid in client.get_status():
                        terminate = getattr(client, "request_termination", None)
                        require(callable(terminate), "Installed ARTIQ scheduler has no supported request_termination method.", "cleanup_error", "cleanup")
                        terminate(self.rid)
                        deadline = time.monotonic() + 5
                        while self.rid in client.get_status() and time.monotonic() < deadline:
                            time.sleep(0.1)
                    self.artiq_finished = self.rid not in client.get_status()
                finally:
                    client.close_rpc()
            except Exception as error:
                problems.append(f"ARTIQ cleanup failed: {error}")
        ended = (not self.deploy_attempted or self.job_stopped) and (not self.artiq_attempted or self.artiq_finished)
        require(ended and not problems, "Cannot establish that this run's jobs ended; journal retained for operator recovery. " + "; ".join(problems), "cleanup_error", "cleanup")
