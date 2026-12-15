"""Execute the pinned host/ARTIQ source with synthetic instrument boundaries.

No Quarc deployment, classifier training, QUA execution, sockets, or hardware.
Reference source is copied to a temporary installation, never edited in place.
"""

from concurrent.futures import Future
import ast
import importlib.abc
import importlib.util
from pathlib import Path
import shutil
import socket
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from quarc_shell._bridge import LAB_20261125, LAB_20261215, SUPPORTED, check_sources, structure_digest
from quarc_shell.contracts import ShellError
from quarc_shell._files import digest, read_json, write_json
from quarc_shell.runner import run


def module(name, **attributes):
    result = ModuleType(name)
    result.__dict__.update(attributes)
    return result


class LocalModules(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, modules):
        self.modules = modules

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.modules:
            return importlib.util.spec_from_loader(fullname, self, is_package=fullname in ("app", "app.impl", "configuration"))
        return None

    def create_module(self, spec):
        return self.modules[spec.name]

    def exec_module(self, item):
        pass


class ReferenceWorkflowTests(unittest.TestCase):
    image_count = 3

    def setUp(self):
        references = Path(__file__).resolve().parents[2]
        self.qm_source = references / "customer-cqt-wilkowski"
        self.lab_source = references / "cqt-naa-lab"
        if not (self.qm_source / "observe-work/final_tof_sequence.py").is_file():
            self.skipTest("Supported sibling reference repositories are unavailable.")
        # A changed reference must be reviewed, not silently treated as tested.
        self.source_hashes = check_sources(self.qm_source, self.lab_source)
        self.expected_hashes = SUPPORTED
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.platform, self.qm, self.lab = [self.root / name for name in ("platform", "qm", "lab")]
        self.work = self.qm / "observe-work"
        for source, destination in ((self.qm_source / "observe-work", self.work),
                                    (self.lab_source / "experiments", self.lab / "experiments")):
            # Copy only source/settings required for this fixture, not lab data.
            for path in source.rglob("*"):
                if path.is_symlink() or path.suffix not in (".py", ".json", ".yaml", ".csv") or "data_local" in path.parts:
                    continue
                output = destination / path.relative_to(source)
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, output)
        self.bundle_root = self.work / "classical"
        self.bundle_root.mkdir()
        (self.work / "tools").mkdir()
        self.old_bundle = self.bundle_root / "data/original"
        self.make_bundle(self.old_bundle)
        data_path = self.work / "configuration/DATA_CONFIG_CQT.json"
        data = read_json(data_path)
        data["calibration_bundle_dir"] = str(self.old_bundle)
        write_json(data_path, data)
        self.data = DataConfig(data_path)
        self.events, self.datasets = [], {}
        self.settings = self.root / "settings.json"
        write_json(self.settings, {"python_executable": sys.executable, "qm_checkout": str(self.qm), "lab_checkout": str(self.lab)})

    @staticmethod
    def make_bundle(path):
        path.mkdir(parents=True)
        write_json(path / "manifest.json", {"geometry": {"patch_size": 4}})
        np.savetxt(path / "atom_map.txt", [(80 + c * 10, 80 + r * 10) for r in range(21) for c in range(21)])

    def dependencies(self, submission_fails=False):
        case = self
        def noop(*args, **kwargs): return None
        class Bundle:
            n_atoms = 441
            has_matched_filter = True
            reference_image = np.zeros((384, 384), dtype=np.uint16)
            lattice_vectors = {"grid": [21, 21]}
            validation = SimpleNamespace(n_train=4, n_test=2)
            @classmethod
            def load(cls, path):
                if not (Path(path) / "manifest.json").is_file(): raise FileNotFoundError(path)
                return cls()

        class Client:
            def __init__(self, host, port, target): self.target = target
            def set(self, key, value, **kwargs): case.datasets[key] = value
            def submit(self, pipeline, expid, *args):
                case.events.append("artiq_submit")
                if submission_fails: raise RuntimeError("synthetic ARTIQ submission failure")
                case.assertEqual(expid["file"], "scripts/tof_tweezer_sequence.py")
                case.assertEqual(case.datasets["num_shots"], 2)
                return 23
            def get_status(self): return {}
            def close_rpc(self): pass

        class Job:
            status = SimpleNamespace(trigger_error=None)
            def wait(self, **kwargs): case.events.append("wait")
            def stop(self): case.events.append("stop")
            def timing(self): return {"module": [{"kind": "call"}]}
            def logs(self): return {"TofExperiment": "Job id: synthetic-reference"}

        def qua_module(cls, **kwargs):
            if cls.__name__ == "TofExperiment":
                instance = cls()
                instance.observe = kwargs["observe"]
                return instance
            return SimpleNamespace()

        def deploy(entry, **kwargs):
            case.events.append("deploy")
            case.assertEqual(entry.__self__.num_shots, 2)
            case.assertEqual(entry.__func__.__globals__["CQT_NAA_ROOT"], case.lab)
            return Job()

        def capture(job, *, count, **kwargs):
            case.events.append("capture")
            case.assertEqual(count, 2 * case.image_count)
            future = Future()
            future.set_result([np.zeros((384, 384), dtype=np.uint16) for _ in range(count)])
            return future

        def save_frames(frames, destination):
            destination.mkdir()
            for i, frame in enumerate(frames): frame.tofile(destination / f"frame_{i}.raw")
            case.data.update(frame_height=384, frame_width=384)
            case.data.save()

        def calibrate(*, image_dir, output_dir, max_images=200, **kwargs):
            case.events.append("train")
            case.assertEqual(len(list(image_dir.glob("*.raw"))), 2 * case.image_count)
            case.make_bundle(output_dir)
            return Bundle()

        def fetch(job, name, target, streams):
            case.events.append("fetch")
            if "atom_location" in streams:
                value = np.zeros((2, case.image_count, 21, 21), dtype=int)
                value[:, 1:] = np.rot90(np.asarray(case.data["atom_target_location"]), -1)
                return {"atom_location": {"value": value.ravel()}}
            return {key: {"value": np.asarray([0, 1000])} for key in streams}

        shared = module("shared", __file__=str(self.work / "shared.py"), CURRENT_DIR=self.work, DataConfig=self.data,
                        default_output_dir=noop, camera_config=noop, fetch_job_result=fetch, calibration_patch_size=lambda *args: 4,
                        capture_frames_async=capture, save_frames=save_frames, calibrate_atom_classifier=calibrate,
                        print_frame_timing=noop, plot_frames=noop, plot_frame=noop)
        configuration = module("configuration", __file__=str(self.work / "configuration/__init__.py"), __path__=[],
                               NUM_X_TWEEZERS=7, all_tweezer_elements=["x1", "y1"], number_of_segments=100,
                               segment_length=1000, x_tweezer_elements=["x1"], x_tweezer_phases=[0],
                               y_tweezer_elements=["y1"], y_tweezer_phases=[0])
        app = module("app", __file__=str(self.work / "app/__init__.py"), __path__=[str(self.work / "app")])
        impl = module("app.impl", __file__=str(self.work / "app/impl/__init__.py"), __path__=[str(self.work / "app/impl")])
        local = LocalModules({"configuration": configuration, "shared": shared, "app": app, "app.impl": impl})
        quarc = module("quarc", build=lambda *args: self.events.append("build"), module=qua_module, run=deploy,
                       Transport=SimpleNamespace(OPNIC="opnic", GRPC="grpc"), Debug=lambda **kwargs: None,
                       INFO=1, timeouts=lambda **kwargs: None, target=lambda *args: SimpleNamespace())
        observe = module("quarc_observe", Observe=type("Observe", (), {}), __path__=[])
        for name in ["ConditionalLoadConfig", "MatchedFilterConfig", "ObserveModuleConfig", "MockClassifierConfig", "NoOpPlannerConfig"]:
            setattr(observe, name, lambda **kwargs: SimpleNamespace())
        hardware = {"quarc": quarc, "quarc_observe": observe,
                    "quarc_observe.interfaces": module("quarc_observe.interfaces", FrameTransferInterface=object(), ObserveInterface=object()),
                    "quarc_observe.packets": module("quarc_observe.packets", MAX_CHUNK_ACTIONS=8),
                    "quarc_observe.calibration": module("quarc_observe.calibration", __path__=[]),
                    "quarc_observe.calibration.bundle": module("quarc_observe.calibration.bundle", CalibrationBundle=Bundle),
                    "sipyco": module("sipyco", __path__=[]), "sipyco.pc_rpc": module("sipyco.pc_rpc", Client=Client),
                    "qm": module("qm", __path__=[]), "qm.qua": module("qm.qua"),
                    "qm_runtime": module("qm_runtime", __path__=[]), "qm_runtime.qua": module("qm_runtime.qua", __path__=[]),
                    "qm_runtime.qua.debug": module("qm_runtime.qua.debug", INFO=1, qm_debug=noop),
                    "amplitude_calibration": module("amplitude_calibration", load_xy_amp_calibration=lambda **kwargs: (None, None), check_tweezer_computation_latency=noop),
                    "qualang_tools": module("qualang_tools"), "dotenv": module("dotenv"), "grpc": module("grpc")}
        for name in ["align", "assign", "declare", "declare_stream", "for_", "frame_rotation_2pi", "if_", "play", "save", "stream_processing", "wait", "while_", "wait_for_trigger", "Cast", "fixed", "ramp_to_zero", "update_frequency", "Math", "else_"]:
            setattr(hardware["qm.qua"], name, noop)
        for name in ["generated", "generated.qua", "generated.qua.modules", "qua_macros"]:
            hardware[name] = module(name, __path__=[])
        hardware["generated.qua.modules.tof_experiment"] = module("generated.qua.modules.tof_experiment", TofExperiment=type("GeneratedBase", (), {}))
        for name, functions in [("array_sorting_macros", ["assign_tweezers_to_atoms", "find_number_of_tweezers", "get_current_row", "get_current_row_aod"]),
                                ("minimal_jerk", ["play_minimal_jerk_chirp"]), ("long_wait", ["long_wait"])]:
            hardware["qua_macros." + name] = module("qua_macros." + name, **{key: noop for key in functions})
        return hardware, local

    def execute_reference(self, mode, accept=False, submission_fails=False):
        # Import plotting extensions outside patch.dict(sys.modules): restoring
        # that dictionary must not unload native extensions between snapshots.
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot
        import contourpy
        request_path = self.root / "request.json"
        write_json(request_path, {"schema_version": 1, "run_id": "reference", "mode": mode, "shots": 2, "accept_calibration": accept})
        hardware, finder = self.dependencies(submission_fails)
        sys.meta_path.insert(0, finder)
        try:
            with patch.dict(sys.modules, hardware), patch.object(socket.socket, "connect", side_effect=AssertionError("Network forbidden in reference test")):
                result = run(request_path, self.settings, platform_root=self.platform)
        finally:
            sys.meta_path.remove(finder)
        # Only mutable fixture configurations may change, not source originals.
        self.assertEqual(check_sources(self.qm_source, self.lab_source), self.source_hashes)
        self.assertEqual(check_sources(self.qm, self.lab), {str((self.qm if repo == "qm" else self.lab) / relative): expected for (repo, relative), expected in self.expected_hashes.items()})
        return result

    def test_actual_host_and_artiq_calibration_reject(self):
        result = self.execute_reference("calibration")
        self.assertEqual(result["status"], "succeeded", result)
        self.assertFalse(result["calibration"]["selected_for_future_runs"])
        self.assertEqual(self.datasets["num_shots"], 2)
        self.assertLess(self.events.index("deploy"), self.events.index("artiq_submit"))
        self.assertLess(self.events.index("capture"), self.events.index("artiq_submit"))

    def test_actual_host_and_artiq_calibration_accept(self):
        result = self.execute_reference("calibration", accept=True)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertTrue(result["calibration"]["selected_for_future_runs"])

    def test_actual_host_and_artiq_rearrangement(self):
        result = self.execute_reference("rearrangement")
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["completed_shots"], 2)
        after = next(item for item in result["artifacts"] if item["kind"] == "occupation_after")
        self.assertEqual(np.load(after["path"]).shape, (2, 21, 21))
        self.assertNotIn("train", self.events)

    def test_actual_lab_runner_cannot_hide_failed_submission(self):
        result = self.execute_reference("rearrangement", submission_fails=True)
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("synthetic ARTIQ submission failure", result["errors"][0]["message"])
        self.assertEqual(result["cleanup"]["status"], "incomplete")


class UpdatedReferenceWorkflowTests(ReferenceWorkflowTests):
    """Actual supplied lab launcher/class definitions; instrument calls synthetic."""

    def setUp(self):
        super().setUp()
        fixtures = Path(__file__).parent / "fixtures/quarc_shell/20261125"
        for name, relative in [
            ("final_tof_sequence.py", "final_tof_sequence.py"),
            ("tof_experiment.py", "app/impl/tof_experiment.py"),
        ]:
            shutil.copyfile(fixtures / name, self.work / relative)
        self.expected_hashes = SUPPORTED | LAB_20261125

    def dependencies(self, submission_fails=False):
        hardware, local = super().dependencies(submission_fails)
        hardware["qm"].QuantumMachinesManager = type("SyntheticQMM", (), {})
        hardware["sort_loss_analysis"] = module("sort_loss_analysis", analyse_sort_loss=lambda *args: None)
        return hardware, local

    def test_mixed_snapshots_are_rejected(self):
        for relative in ("final_tof_sequence.py", "app/impl/tof_experiment.py"):
            path = self.work / relative
            supplied = path.read_bytes()
            path.write_bytes((self.qm_source / "observe-work" / relative).read_bytes())
            try:
                with self.assertRaisesRegex(ShellError, "Unsupported source combination"):
                    check_sources(self.qm, self.lab)
            finally:
                path.write_bytes(supplied)

    def test_unreviewed_changes_are_rejected(self):
        path = self.work / "final_tof_sequence.py"
        path.write_text(path.read_text().replace("CALIBRATION_GAP_S = 0.2", "CALIBRATION_GAP_S = 0.3"))
        with self.assertRaisesRegex(ShellError, "Experiment instructions changed"):
            check_sources(self.qm, self.lab)

    def test_comments_and_formatting_preserve_exact_hash_reporting(self):
        before = check_sources(self.qm, self.lab)
        for repo, relative in SUPPORTED:
            path = (self.qm if repo == "qm" else self.lab) / relative
            path.write_text("# formatting-only lab edit\n\n" + ast.unparse(ast.parse(path.read_bytes())) + "\n")
        after = check_sources(self.qm, self.lab)
        self.assertNotEqual(before, after)
        for path, sha in after.items():
            self.assertEqual(sha, digest(Path(path).read_bytes()))

    def test_overridden_defaults_are_accepted(self):
        for relative in ("final_tof_sequence.py", "app/impl/tof_experiment.py"):
            path = self.work / relative
            tree = ast.parse(path.read_bytes())
            for node in tree.body:
                if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                    if node.targets[0].id in ("CALIBRATE", "CALIBRATION_BUNDLE_DIR", "CQT_NAA_ROOT"):
                        node.value = ast.Constant("ignored original default")
            path.write_text(ast.unparse(tree) + "\n")
        check_sources(self.qm, self.lab)

    def test_missing_control_and_extra_deployment_have_specific_errors(self):
        path = self.work / "final_tof_sequence.py"
        original = path.read_text()
        for source, message in [
            (original.replace("CALIBRATE =", "RENAMED_CALIBRATE ="), "Required settings"),
            (original + "\nquarc.run(experiment.run)\n", "Required sequence execution calls"),
        ]:
            with self.subTest(message=message):
                path.write_text(source)
                with self.assertRaisesRegex(ShellError, message):
                    check_sources(self.qm, self.lab)
        path.write_text(original)

    def test_instruction_order_and_algorithm_changes_are_rejected(self):
        path = self.work / "final_tof_sequence.py"
        path.write_text(path.read_text().replace("    _start_artiq_sequence(", "    job.wait(timeout=1)\n    _start_artiq_sequence("))
        with self.assertRaisesRegex(ShellError, "Experiment instructions changed"):
            check_sources(self.qm, self.lab)
        path.write_bytes((Path(__file__).parent / "fixtures/quarc_shell/20261125/final_tof_sequence.py").read_bytes())
        implementation = self.work / "app/impl/tof_experiment.py"
        implementation.write_text(implementation.read_text().replace("DO_SORT = True", "DO_SORT = False"))
        with self.assertRaisesRegex(ShellError, "Experiment instructions changed"):
            check_sources(self.qm, self.lab)


class RectangularTargetWorkflowTests(UpdatedReferenceWorkflowTests):
    """Current lab geometry, actual supplied host, synthetic instruments."""

    def setUp(self):
        super().setUp()
        geometry = read_json(Path(__file__).parent / "fixtures/quarc_shell/20261125/geometry_21x10.json")
        self.data.update(geometry)
        self.data.save()

    def execute_reference(self, *args, **kwargs):
        result = super().execute_reference(*args, **kwargs)
        self.assertEqual(result["target"], {"rows": 21, "columns": 10, "sites": 210})
        self.assertEqual(read_json(self.data.path)["atom_target_location"], self.data["atom_target_location"])
        return result


class CurrentLabWorkflowTests(UpdatedReferenceWorkflowTests):
    """December QM sources and lab settings; instrument execution synthetic."""

    image_count = 2

    def setUp(self):
        super().setUp()
        fixtures = Path(__file__).parent / "fixtures/quarc_shell/20261215"
        for name, destination in (("qm", self.qm), ("lab", self.lab)):
            for path in (fixtures / name).rglob("*"):
                if path.is_file():
                    output = destination / path.relative_to(fixtures / name)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, output)
        self.data.update(read_json(self.data.path))
        self.data["calibration_bundle_dir"] = str(self.old_bundle)
        self.data.save()
        self.expected_hashes = SUPPORTED | LAB_20261215

    def execute_reference(self, *args, **kwargs):
        result = super().execute_reference(*args, **kwargs)
        self.assertEqual(result["target"], {"rows": 21, "columns": 10, "sites": 210})
        if result["status"] == "succeeded":
            self.assertEqual(read_json(self.platform / "lab_reports/reference/report.json")["configuration"]["image_count"], 2)
        return result

    def test_old_shared_source_with_new_experiment_is_rejected(self):
        path = self.work / "shared.py"
        path.write_bytes((self.qm_source / "observe-work/shared.py").read_bytes())
        with self.assertRaisesRegex(ShellError, "Unsupported source combination"):
            check_sources(self.qm, self.lab)

    def test_accepted_edits_execute_with_requested_mode_in_both_operations(self):
        # Reuse inherited mode-specific tests on this edited snapshot. Each
        # subtest gets a new installation because run IDs must never be reused.
        for mode in ("rearrangement", "calibration"):
            with self.subTest(mode=mode):
                case = CurrentLabWorkflowTests("test_actual_host_and_artiq_rearrangement")
                case.setUp()
                try:
                    path = case.work / "final_tof_sequence.py"
                    tree = ast.parse(path.read_bytes())
                    for node in tree.body:
                        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                            if node.targets[0].id == "CALIBRATE":
                                node.value = ast.Constant(mode != "calibration")
                            elif node.targets[0].id in ("CQT_NAA_ROOT", "CALIBRATION_BUNDLE_DIR"):
                                node.value = ast.Constant("/unused-original-default")
                    original_structure = structure_digest(path.read_bytes(), path)
                    path.write_text("# accepted lab edit\n" + ast.unparse(tree) + "\n")
                    self.assertEqual(structure_digest(path.read_bytes(), path), original_structure)
                    # The source-integrity assertion should use edited bytes.
                    case.expected_hashes = case.expected_hashes | {("qm", "observe-work/final_tof_sequence.py"): digest(path.read_bytes())}
                    result = case.execute_reference(mode)
                    self.assertEqual(result["status"], "succeeded", result)
                finally:
                    case.doCleanups()


class DataConfig(dict):
    def __init__(self, path):
        self.path = path
        super().__init__(read_json(path))

    def save(self):
        write_json(self.path, self)


if __name__ == "__main__":
    unittest.main()
