"""Offline runner checks: temporary fixtures and synthetic jobs only."""

import ast
from concurrent.futures import Future
from contextlib import ExitStack
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from types import ModuleType
import unittest
from unittest.mock import patch

import numpy as np

from quarc_shell._bridge import Bridge, adapted_tree, check_sources
from quarc_shell._experiment import ObservedFuture, ObservedJob
from quarc_shell._files import ShotTransaction, checkout_lock, digest, read_json, shot_bytes, write_json
from quarc_shell.contracts import Request, Settings, ShellError, target_summary
from quarc_shell.runner import Interrupted, Session, run


def request(mode="rearrangement", accept=False, run_id="offline_1"):
    return dict(schema_version=1, run_id=run_id, mode=mode, shots=2, accept_calibration=accept)


class ContractTests(unittest.TestCase):
    def test_reviewed_targets_reject_holes_shifts_and_invalid_values(self):
        rectangular = [[int(5 <= c < 15) for c in range(21)] for r in range(21)]
        self.assertEqual(target_summary(rectangular), {"rows": 21, "columns": 10, "sites": 210})
        legacy = [[int(7 <= r <= 13 and 7 <= c <= 13) for c in range(21)] for r in range(21)]
        self.assertEqual(target_summary(legacy), {"rows": 7, "columns": 7, "sites": 49})
        hole = [row[:] for row in rectangular]
        hole[0][5] = 0
        invalid = [row[:] for row in rectangular]
        invalid[0][5] = 2
        shifted = [[int(6 <= c < 16) for c in range(21)] for r in range(21)]
        for value in (None, [], rectangular[:-1], hole, invalid, shifted):
            with self.subTest(value=value), self.assertRaises(ShellError):
                target_summary(value)

    def test_request_rejects_ambiguous_values(self):
        for update in [dict(shots=True), dict(shots=0), dict(schema_version=True), dict(run_id="../escape"),
                       dict(accept_calibration=True), dict(extra=1), dict(mode="unknown")]:
            with self.subTest(update=update), self.assertRaises(ShellError):
                Request.parse(request() | update)
        self.assertEqual(Request.parse(request("calibration", True)).shots, 2)

    def test_settings_preserve_venv_executable_name(self):
        value = Settings.parse(dict(python_executable=sys.executable, qm_checkout="/tmp/qm", lab_checkout="/tmp/lab"))
        self.assertEqual(value.python_executable, Path(os.path.abspath(sys.executable)))
        for timeout in [True, 0, -1, float("inf"), float("nan")]:
            with self.assertRaises(ShellError):
                Settings.parse(dict(python_executable=sys.executable, qm_checkout="/tmp/qm", lab_checkout="/tmp/lab", run_timeout_seconds=timeout))


class FileTests(unittest.TestCase):
    def test_yaml_preserves_comments_and_restores_exact_bytes(self):
        original = b"# header\r\nscan:\r\n  num_shots: 100 # keep me\r\n  tof_list: [0.01, 0.16]\r\n"
        self.assertEqual(shot_bytes(original, 2), original.replace(b"100", b"2"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, journal = root / "shot.yaml", root / "journal.json"
            path.write_bytes(original)
            transaction = ShotTransaction(path, journal, "test", 2)
            transaction.apply()
            self.assertEqual(read_json(journal)["state"], "prepared")
            transaction.restore()
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse(journal.exists())

    def test_yaml_conflict_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / "shot.yaml"
            path.write_text("scan:\n  num_shots: 100\n")
            transaction = ShotTransaction(path, root / "recovery.json", "test", 2)
            transaction.apply()
            path.write_text("scan:\n  num_shots: 37\n")
            with self.assertRaises(ShellError):
                transaction.restore()
            self.assertIn("37", path.read_text())
            self.assertTrue(transaction.journal.exists())

    def test_ambiguous_yaml_and_aliases_rejected(self):
        for text in ["scan:\n  num_shots: 1\n  num_shots: 2\n", "scan: &a\n  num_shots: 1\nother: *a\n", "scan:\n  num_shots: [1,2]\n"]:
            with self.assertRaises(ShellError):
                shot_bytes(text.encode(), 2)

    def test_transaction_cannot_overwrite_or_remove_another_journal(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, journal = root / "shots.yaml", root / "recovery.json"
            path.write_text("scan:\n  num_shots: 100\n")
            transaction = ShotTransaction(path, journal, "new_run", 2)
            write_json(journal, {"run_id": "another_run", "state": "runner_exit_unknown"})
            saved = journal.read_bytes()
            with self.assertRaises(ShellError): transaction.apply()
            with self.assertRaises(ShellError): transaction.restore()
            self.assertEqual(journal.read_bytes(), saved)
            self.assertIn("100", path.read_text())

    def test_transaction_refuses_changed_journal_ownership(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, journal = root / "shots.yaml", root / "recovery.json"
            path.write_text("scan:\n  num_shots: 100\n")
            transaction = ShotTransaction(path, journal, "our_run", 2)
            transaction.apply()
            write_json(journal, read_json(journal) | {"run_id": "another_run"})
            with self.assertRaises(ShellError): transaction.restore()
            self.assertIn("2", path.read_text())
            self.assertEqual(read_json(journal)["run_id"], "another_run")

    def test_lock_refuses_another_process(self):
        with tempfile.TemporaryDirectory() as folder, checkout_lock(Path(folder)):
            command = "from pathlib import Path; from quarc_shell._files import checkout_lock; import sys\nwith checkout_lock(Path(sys.argv[1])): pass"
            result = subprocess.run([sys.executable, "-c", command, folder], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Another shell run", result.stderr)


class SourceTests(unittest.TestCase):
    def test_invalid_source_reports_setup_error_without_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "host.py"
            path.write_text("def broken(:\n")
            with patch("quarc_shell._bridge.SUPPORTED", {("qm", "host.py"): "unmatched"}):
                with self.assertRaisesRegex(ShellError, "Cannot parse experiment source") as error:
                    check_sources(Path(folder), Path(folder))
            self.assertEqual(error.exception.stage, "setup")

    def test_scoped_adaptation_and_changed_structure(self):
        source = '''from pathlib import Path
CQT_NAA_ROOT = Path("/old")
CALIBRATE = True
CALIBRATION_BUNDLE_DIR = Path("/old_bundle")
def start():
    runner_module.run()
quarc.run(experiment.run)
capture_frames_async(job)
default_output_dir(__file__)
calibrate_atom_classifier()
input("Accept calibration bundle? (y/n) ")
'''
        values = {"CQT_NAA_ROOT": Path("/new"), "CALIBRATE": False, "CALIBRATION_BUNDLE_DIR": Path("/new_bundle")}
        tree = adapted_tree(source, "launcher.py", values, host=True)
        text = ast.unparse(tree)
        self.assertIn("_shell.deploy(quarc.run, experiment.run)", text)
        self.assertIn("_shell.artiq(runner_module)", text)
        self.assertIn("CALIBRATE = False", text)
        self.assertIn("Path('/new')", text)
        with self.assertRaises(ShellError):
            adapted_tree(source + "\nquarc.run(other)\n", "launcher.py", values, host=True)
        with self.assertRaises(ShellError):
            adapted_tree(source.replace("Accept calibration bundle? (y/n) ", "New prompt"), "launcher.py", values, host=True)

    def test_source_digest_refuses_drift(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "host.py"
            path.write_text("pass\n")
            with patch("quarc_shell._bridge.SUPPORTED", {("qm", "host.py"): digest(path.read_bytes())}):
                check_sources(Path(folder), Path(folder))
                path.write_text("raise Exception()\n")
                with self.assertRaises(ShellError):
                    check_sources(Path(folder), Path(folder))

    def test_reference_launcher_compiles_without_importing_hardware(self):
        root = Path(__file__).resolve().parents[2]
        qm, lab = root / "customer-cqt-wilkowski", root / "cqt-naa-lab"
        if not (qm / "observe-work/final_tof_sequence.py").exists():
            self.skipTest("Optional sibling source references are unavailable.")
        try:
            check_sources(qm, lab)
        except ShellError:
            self.skipTest("Sibling checkouts no longer match the supported reference.")
        session = SimpleNamespace(work=qm / "observe-work", settings=SimpleNamespace(lab_checkout=Path("/new/lab")),
                                  request=SimpleNamespace(mode="rearrangement"), bundle_output=Path("/new/bundle"))
        before = {str(p): digest(p.read_bytes()) for p in (session.work / "final_tof_sequence.py", session.work / "app/impl/tof_experiment.py")}
        bridge = Bridge(session)
        self.assertIsNotNone(bridge.code)
        self.assertEqual(before, {p: digest(Path(p).read_bytes()) for p in before})


class FakeBridge:
    """Exercise orchestration and real delegates without QM imports."""

    behavior = "success"

    def __init__(self, session):
        self.session = session
        cls = SimpleNamespace(num_shots=session.request.shots, DO_SORT=session.request.mode == "rearrangement", SORT_ROUNDS=2)
        self.namespace = {"TofExperiment": cls, "FRAMES_PER_SHOT": 3, "plan": SimpleNamespace(nb_of_rows=21, nb_of_cols=21,
            atom_target_list=[[int(7 <= r <= 13 and 7 <= c <= 13) for c in range(21)] for r in range(21)])}

    def execute(self):
        s = self.session
        s.check_shots()
        if self.behavior == "timeout":
            time.sleep(2)
        if self.behavior == "interrupt":
            os.kill(os.getpid(), signal.SIGTERM)
        if self.behavior == "conflict":
            s.yaml_path.write_text("scan:\n  num_shots: 999\n")
            raise RuntimeError("external edit")
        if self.behavior == "deploy_unknown":
            s.deploy_attempted = True
            raise RuntimeError("deployment response lost")
        job = SimpleNamespace(status=SimpleNamespace(trigger_error=None), wait=lambda **kw: None, stop=lambda: None)
        wrapped = s.deploy(lambda *args, **kwargs: job)
        s.artiq_attempted = s.artiq_finished = True
        s.rid = 7
        wrapped.wait()
        wrapped.stop()
        if self.behavior == "failure":
            raise RuntimeError("synthetic execution failure")
        if s.request.mode == "calibration":
            s.capture_info = {"count": s.request.shots * 3, "missing_indices": [], "complete": True}
            def train(*, output_dir, max_images=200):
                output_dir.mkdir(parents=True)
                write_json(output_dir / "manifest.json", {"generated": True})
                return SimpleNamespace(validation=None)
            s.calibrate(train, output_dir=s.bundle_output)
            if s.accept("Accept calibration bundle? (y/n) ") == "y":
                data = read_json(s.data_path)
                data["calibration_bundle_dir"] = str(s.bundle_output)
                write_json(s.data_path, data)
            raise SystemExit(0)
        shape = (s.request.shots, 21, 21)
        np.save(s.output_dir / "atom_location.npy", np.zeros(shape, dtype=int))
        if self.behavior != "missing_output":
            np.save(s.output_dir / "atom_location_after_sort.npy", np.ones(shape, dtype=int))


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.platform, self.qm, self.lab = [self.root / name for name in ("platform", "qm", "lab")]
        self.work = self.qm / "observe-work"
        self.work.mkdir(parents=True)
        self.yaml_path = self.lab / "experiments/tof_tweezer/tof_tweezer_sequence.yaml"
        self.yaml_path.parent.mkdir(parents=True)
        self.original = b"# input\nscan:\n  num_shots: 100 # retain\n  tof_list: [0.01, 0.16, 0.31]\n"
        self.yaml_path.write_bytes(self.original)
        self.data_path = self.work / "configuration/DATA_CONFIG_CQT.json"
        self.old_bundle = self.work / "old_bundle"
        self.old_bundle.mkdir()
        write_json(self.old_bundle / "manifest.json", {"original": True})
        write_json(self.data_path, {"calibration_bundle_dir": str(self.old_bundle)})
        for rel in ["configuration/TELEDYNE_CONFIG_CQT_21x21.json", "configuration/OPX_CQT.py", "app/impl/aod_move_experiment.py",
                    "configuration/x_amplitude_calibration_coefs.csv", "configuration/y_amplitude_calibration_coefs.csv"]:
            p = self.work / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}")
        for name in ["experiments.yaml", "launcher_config.yaml"]:
            p = self.lab / "experiments/runners" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}")
        self.request_path, self.settings_path = self.root / "request.json", self.root / "settings.json"
        write_json(self.request_path, request())
        write_json(self.settings_path, dict(python_executable=sys.executable, qm_checkout=str(self.qm), lab_checkout=str(self.lab)))

    @staticmethod
    def preflight(s):
        s.image_count = 3
        s.previous_bundle = s.work / "old_bundle"
        s.bundle_output = s.work / "new_bundles" / s.request.run_id
        s.result.update(geometry={"rows": 21, "columns": 21}, target={"rows": 7, "columns": 7, "sites": 49})

    def invoke(self, behavior="success"):
        with ExitStack() as stack:
            stack.enter_context(patch("quarc_shell.runner.check_sources", return_value={}))
            stack.enter_context(patch("quarc_shell._bridge.check_sources", return_value={}))
            stack.enter_context(patch.object(Session, "preflight", self.preflight))
            stack.enter_context(patch.object(Session, "load_bundle", return_value=SimpleNamespace()))
            stack.enter_context(patch("quarc_shell.runner.Bridge", FakeBridge))
            stack.enter_context(patch.object(FakeBridge, "behavior", behavior))
            return run(self.request_path, self.settings_path, platform_root=self.platform)

    def test_success_restores_yaml_and_returns_measured_files(self):
        value = self.invoke()
        self.assertEqual(value["status"], "succeeded", value)
        self.assertEqual(value["completed_shots"], 2)
        self.assertEqual(self.yaml_path.read_bytes(), self.original)
        self.assertFalse((self.qm / ".quarc_shell_recovery.json").exists())
        report = self.platform / "lab_reports/offline_1/report.json"
        self.assertEqual(read_json(report)["result"], value)
        self.assertEqual(Path(value["log_path"]).read_bytes(), report.with_name("execution.log").read_bytes())
        self.assertEqual({x["kind"] for x in value["artifacts"]}, {"occupation_before", "occupation_after"})

    def test_execution_error_restores_and_logs_failure(self):
        value = self.invoke("failure")
        self.assertEqual(value["status"], "failed")
        self.assertEqual(self.yaml_path.read_bytes(), self.original)
        self.assertIn("synthetic execution failure", Path(value["log_path"]).read_text())

    def test_missing_output_fails_instead_of_returning_success(self):
        value = self.invoke("missing_output")
        self.assertEqual(value["status"], "failed")
        self.assertEqual(value["errors"][0]["stage"], "collection")
        self.assertEqual(value["errors"][0]["code"], "output_error")
        self.assertEqual(value["artifacts"][0]["kind"], "occupation_before")

    def test_conflicting_edit_keeps_recovery_journal(self):
        value = self.invoke("conflict")
        self.assertEqual(value["cleanup"]["status"], "incomplete")
        self.assertIn("999", self.yaml_path.read_text())
        self.assertTrue((self.qm / ".quarc_shell_recovery.json").exists())

    def test_unknown_deployment_does_not_restore_settings(self):
        value = self.invoke("deploy_unknown")
        self.assertEqual(value["cleanup"]["status"], "incomplete")
        self.assertNotEqual(self.yaml_path.read_bytes(), self.original)
        self.assertTrue((self.qm / ".quarc_shell_recovery.json").exists())

    def test_calibration_both_acceptance_choices_leave_old_contents_intact(self):
        for accept in [False, True]:
            run_id = f"calibration_{accept}"
            write_json(self.request_path, request("calibration", accept, run_id))
            value = self.invoke()
            self.assertEqual(value["status"], "succeeded", value)
            self.assertEqual(value["calibration"]["selected_for_future_runs"], accept)
            self.assertEqual(read_json(self.old_bundle / "manifest.json"), {"original": True})
            self.assertEqual(self.yaml_path.read_bytes(), self.original)

    def test_timeout_is_reported_and_restored(self):
        settings = read_json(self.settings_path) | {"run_timeout_seconds": 0.03}
        write_json(self.settings_path, settings)
        value = self.invoke("timeout")
        self.assertEqual(value["status"], "failed")
        self.assertEqual(value["errors"][0]["code"], "execution_timeout")
        self.assertEqual(self.yaml_path.read_bytes(), self.original)

    def test_sigterm_is_reported_as_interrupted(self):
        value = self.invoke("interrupt")
        self.assertEqual(value["status"], "interrupted")
        self.assertEqual(self.yaml_path.read_bytes(), self.original)

    def test_interruption_during_cleanup_preserves_unknown_state_and_journal(self):
        previous = os.environ.get("CURRENT_ENV")
        with patch.object(Session, "settle_hardware", side_effect=Interrupted("cleanup interrupted")):
            value = self.invoke()
        self.assertEqual(value["status"], "interrupted")
        self.assertEqual(value["cleanup"]["status"], "unknown")
        self.assertTrue((self.qm / ".quarc_shell_recovery.json").is_file())
        self.assertNotEqual(self.yaml_path.read_bytes(), self.original)
        self.assertEqual(os.environ.get("CURRENT_ENV"), previous)

    def test_journal_created_before_apply_is_left_untouched(self):
        def conflict(transaction):
            write_json(transaction.journal, {"run_id": "other", "state": "runner_exit_unknown"})
            raise ShellError("run_conflict", "setup", "Another recovery marker appeared.")
        with patch.object(ShotTransaction, "apply", conflict):
            value = self.invoke()
        self.assertEqual(value["status"], "failed")
        self.assertEqual(read_json(self.qm / ".quarc_shell_recovery.json")["run_id"], "other")
        self.assertEqual(self.yaml_path.read_bytes(), self.original)

    def test_invalid_request_has_portable_diagnostics_before_dependencies(self):
        self.request_path.write_text('{"shots": true}')
        value = run(self.request_path, self.settings_path, platform_root=self.platform)
        self.assertEqual(value["errors"][0]["code"], "invalid_request")
        self.assertTrue(Path(value["log_path"]).is_file())
        self.assertEqual(self.yaml_path.read_bytes(), self.original)

    def test_recovery_journal_prevents_new_deployment(self):
        write_json(self.qm / ".quarc_shell_recovery.json", {"state": "unfinished"})
        value = self.invoke()
        self.assertEqual(value["errors"][0]["code"], "run_conflict")
        self.assertEqual(self.yaml_path.read_bytes(), self.original)

    def test_run_id_reuse_does_not_overwrite_existing_reports(self):
        self.invoke()
        path = self.platform / "lab_reports/offline_1/report.json"
        original = path.read_bytes()
        with self.assertRaises(ShellError):
            self.invoke()
        self.assertEqual(path.read_bytes(), original)

    def test_existing_qm_run_directory_is_not_overwritten(self):
        directory = self.work / "data_local/shell_runs/offline_1"
        directory.mkdir(parents=True)
        (directory / "execution.log").write_text("original run")
        value = self.invoke()
        self.assertEqual(value["errors"][0]["code"], "run_conflict")
        self.assertEqual((directory / "execution.log").read_text(), "original run")
        self.assertFalse((directory / "result.json").exists())

    def test_source_refusal_happens_before_imports_or_yaml_changes(self):
        with patch.object(Session, "preflight", side_effect=AssertionError("must not import hardware")):
            value = run(self.request_path, self.settings_path, platform_root=self.platform)
        self.assertEqual(value["errors"][0]["code"], "missing_path")
        self.assertEqual(self.yaml_path.read_bytes(), self.original)
        self.assertIsNone(value["run_dir"])

    def test_artiq_submission_exception_is_not_hidden_by_lab_runner(self):
        for fails in [True, False]:
            s = Session(self.request_path, self.settings_path, self.platform)
            s.request = Request.parse(request())
            s.settings = Settings.parse(read_json(self.settings_path))
            s.work, s.yaml_path = self.work, self.yaml_path
            s.journal = self.qm / "recovery.json"
            s.transaction = ShotTransaction(self.yaml_path, s.journal, "artiq", 2)
            s.transaction.apply()
            s.job = object()
            module = ModuleType("artiq_submit")
            module.submit = lambda *args, **kwargs: 91

            class Scheduler:
                registry = {"tof_tweezer": {"file": "scripts/tof_tweezer_sequence.py"}}

                def run(self, name, **kwargs):
                    if fails:
                        raise RuntimeError("submission failed")
                    return module.submit("scripts/tof_tweezer_sequence.py", "TOFTweezerSequence")

            def lab_run(*, yaml_path, scheduler):
                try:
                    scheduler.run("tof_tweezer", params=yaml_path, wait=True)
                except Exception:
                    return None  # The real lab runner also catches the error.

            try:
                with patch.dict(sys.modules, {"artiq_submit": module}):
                    runner = SimpleNamespace(ARTIQScheduler=Scheduler, run=lab_run)
                    if fails:
                        with self.assertRaisesRegex(ShellError, "submission failed"):
                            s.artiq(runner)
                        self.assertFalse(s.artiq_finished)
                    else:
                        s.artiq(runner)
                        self.assertTrue(s.artiq_finished)
                        self.assertEqual(s.rid, 91)
            finally:
                s.transaction.restore()

    def test_calibration_refuses_incomplete_capture_before_training(self):
        s = Session(self.request_path, self.settings_path, self.platform)
        s.request = Request.parse(request("calibration"))
        s.image_count = 3
        s.capture_info = {"count": 6, "complete": False, "missing_indices": [2]}
        with self.assertRaises(ShellError):
            s.calibrate(lambda **kw: self.fail("training must not start"))

    def test_calibration_capture_requires_genuine_frames(self):
        s = Session(self.request_path, self.settings_path, self.platform)
        s.request = Request.parse(request("calibration"))
        future = Future()
        future.set_result([np.zeros((2, 2))])
        seen = []
        s.capture(lambda **kw: seen.append(kw) or future, allow_missing=True)
        self.assertFalse(seen[0]["allow_missing"])

    def test_preflight_validates_geometry_and_exposure_without_live_dependencies(self):
        for folder in ["classical", "tools"]:
            (self.work / folder).mkdir()
        data = {"grid_rows": 21, "grid_cols": 21, "atom_target_location": [[int(7 <= r <= 13 and 7 <= c <= 13) for c in range(21)] for r in range(21)],
                "tweezer_column_location": list(range(21)), "tweezer_row_location": list(range(21)), "calibration_bundle_dir": str(self.old_bundle)}
        write_json(self.data_path, data)
        self.yaml_path.write_text("scan:\n  num_shots: 100\n  tof_list: [0.01, 0.16, 0.31]\ntrigger:\n  wait_for_opx: true\nimaging:\n  cam_exposure: 0.05\n  cam_delay: 0.01\ntweezer:\n  mot_cooling_duration: 0.0\n")
        camera_path = self.work / "configuration/TELEDYNE_CONFIG_CQT_21x21.json"
        write_json(camera_path, {"exposure_us": 50000, "software_trigger": False})
        write_json(self.lab / "experiments/runners/experiments.yaml", {"tof_tweezer": {"file": "scripts/tof_tweezer_sequence.py", "class": "TOFTweezerSequence", "params": "experiments/tof_tweezer/tof_tweezer_sequence.yaml"}})
        s = Session(self.request_path, self.settings_path, self.platform)
        s.settings = Settings.parse(read_json(self.settings_path))
        s.request = Request.parse(request())
        s.work, s.yaml_path, s.data_path, s.camera_path = self.work, self.yaml_path, self.data_path, camera_path
        with patch("quarc_shell._experiment.importlib.import_module"), patch.object(s, "load_bundle"):
            s.preflight()
            self.assertEqual(s.image_count, 3)
            write_json(camera_path, {"exposure_us": 1000, "software_trigger": False})
            with self.assertRaisesRegex(ShellError, "exposure"):
                s.preflight()


class CaptureTests(unittest.TestCase):
    def test_missing_indices_are_recorded_before_blank_replacement(self):
        session = SimpleNamespace(report={"configuration": {}})
        future = Future()
        future.set_result([np.zeros((2, 2)), None, np.ones((2, 2))])
        frames = ObservedFuture(future, session).result()
        self.assertIsNone(frames[1])
        self.assertEqual(session.capture_info["missing_indices"], [1])


if __name__ == "__main__":
    unittest.main()
