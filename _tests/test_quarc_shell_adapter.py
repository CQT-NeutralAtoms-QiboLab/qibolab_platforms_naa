"""Offline subprocess checks using a synthetic runner, with no QM dependencies."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from quarc_shell import adapter
from quarc_shell._files import read_json, write_json
from quarc_shell.contracts import ShellError


# This is deliberately a separate executable: test the actual process/file
# boundary rather than mocking a Popen return value for successful workflows.
FAKE_RUNNER = r'''
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
import struct
import sys
import time

parser = argparse.ArgumentParser()
parser.add_argument('--request', type=Path, required=True)
parser.add_argument('--settings', type=Path, required=True)
args = parser.parse_args()
request = json.loads(args.request.read_text())
settings = json.loads(args.settings.read_text())
root = Path(__file__).resolve().parents[1]
behavior = (root / 'behavior.txt').read_text()
print('Synthetic runner stdout', flush=True)
print('Synthetic runner stderr', file=sys.stderr, flush=True)
if behavior == 'hang':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(10)
if behavior == 'crash':
    os._exit(9)
portable = root / 'lab_reports' / request['run_id']
if behavior == 'malformed':
    (portable / 'report.json').write_text('{bad json')
    sys.exit(0)
if behavior == 'no_manifest':
    sys.exit(0)
run_dir = Path(settings['qm_checkout']) / 'observe-work/data_local/shell_runs' / request['run_id']
run_dir.mkdir(parents=True)
output = run_dir / 'outputs'
output.mkdir()

def array(path, shape, fill=0):
    header = repr({'descr': '<i8', 'fortran_order': False, 'shape': shape})
    header += ' ' * ((64 - (10 + len(header) + 1) % 64) % 64) + chr(10)
    count = 1
    for n in shape: count *= n
    with path.open('wb') as stream:
        stream.write(bytes([147]) + b'NUMPY')
        stream.write(bytes([1, 0]))
        encoded = header.encode('latin1')
        stream.write(struct.pack('<H', len(encoded)))
        stream.write(encoded)
        stream.write(struct.pack('<q', fill) * count)

artifacts = []
calibration = None
if request['mode'] == 'rearrangement':
    for kind, name in [('occupation_before', 'before.npy'), ('occupation_after', 'after.npy')]:
        path = output / name
        shape = (request['shots'] + (1 if behavior == 'bad_shape' else 0), 21, 21)
        array(path, shape, 2 if behavior == 'non_binary' else 0)
        artifacts.append({'kind': kind, 'path': str(path)})
    if behavior == 'missing_output': (output / 'after.npy').unlink()
    if behavior == 'truncated':
        path = output / 'after.npy'
        path.write_bytes(path.read_bytes()[:-1])
else:
    bundle = output / 'bundle'
    bundle.mkdir()
    (bundle / 'manifest.json').write_text('{}')
    (bundle / 'atom_map.txt').write_text('0 0\n')
    accept = request['accept_calibration']
    calibration = {'accept_requested': accept, 'produced_bundle_path': str(bundle),
                   'selected_for_future_runs': accept,
                   'previous_bundle_path': '/previous_bundle',
                   'active_bundle_path': str(bundle) if accept else '/previous_bundle'}
    if behavior == 'wrong_acceptance': calibration['selected_for_future_runs'] = not accept
    artifacts.append({'kind': 'classifier_bundle', 'path': str(bundle)})
failed = behavior == 'reported_failure'
timestamp = datetime.now(timezone.utc).isoformat()
result = {'schema_version': 1, 'run_id': request['run_id'], 'mode': request['mode'],
          'status': 'failed' if failed else 'succeeded', 'requested_shots': request['shots'],
          'completed_shots': None if failed else request['shots'], 'started_at': timestamp, 'finished_at': timestamp,
          'run_dir': str(run_dir), 'log_path': str(run_dir / 'execution.log'),
          'geometry': {'rows': 21, 'columns': 21}, 'target': {'rows': 7, 'columns': 7, 'sites': 49},
          'artifacts': artifacts, 'calibration': calibration, 'cleanup': {'status': 'completed', 'message': None},
          'warnings': [], 'errors': [{'code': 'execution_error', 'stage': 'execution', 'message': 'Synthetic failure'}] if failed else []}
if behavior == 'wrong_id': result['run_id'] = 'different_run'
if behavior == 'target_21x10': result['target'] = {'rows': 21, 'columns': 10, 'sites': 210}
if behavior == 'bad_target': result['target'] = {'rows': 21, 'columns': 10, 'sites': 49}
if behavior == 'incomplete_cleanup': result['cleanup']['status'] = 'unknown'
report = {'schema_version': 1, 'request': request, 'result': result,
          'repositories': {}, 'environment': {}, 'configuration': {}, 'file_changes': []}
if behavior == 'bad_provenance': del report['configuration']
(portable / 'report.json').write_text(json.dumps(report))
(run_dir / 'result.json').write_text(json.dumps(result))
if behavior == 'contradictory_exit': sys.exit(7)
sys.exit(1 if failed else 0)
'''


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.platform = self.root / "platform with spaces"
        self.package = self.platform / "quarc_shell"
        self.package.mkdir(parents=True)
        source = Path(adapter.__file__).resolve().parent
        for name in ("__init__.py", "adapter.py", "contracts.py", "_files.py"):
            shutil.copyfile(source / name, self.package / name)
        (self.package / "runner.py").write_text(FAKE_RUNNER)
        self.behavior = self.platform / "behavior.txt"
        self.behavior.write_text("success")
        self.qm, self.lab = self.root / "qm checkout", self.root / "lab checkout"
        self.qm.mkdir()
        self.lab.mkdir()
        self.settings = self.root / "settings.json"
        write_json(self.settings, {"python_executable": sys.executable, "qm_checkout": str(self.qm), "lab_checkout": str(self.lab)})

    def invoke(self, **kwargs):
        with patch.object(adapter, "__file__", str(self.package / "adapter.py")), patch.object(adapter, "_new_run_id", return_value="offline_adapter"):
            return adapter.run_experiment(self.settings, mode=kwargs.pop("mode", "rearrangement"), shots=2, **kwargs)

    def test_success_uses_real_subprocess_and_synchronizes_records(self):
        result = self.invoke()
        self.assertEqual(result["status"], "succeeded", result)
        portable = self.platform / "lab_reports/offline_adapter"
        report = read_json(portable / "report.json")
        self.assertEqual(report["result"], result)
        self.assertTrue(report["configuration"]["adapter"]["manifest_validated"])
        full = Path(result["run_dir"])
        self.assertEqual(read_json(full / "result.json"), result)
        self.assertEqual((portable / "execution.log").read_bytes(), (full / "execution.log").read_bytes())
        log = (portable / "execution.log").read_text()
        self.assertIn("Synthetic runner stdout", log)
        self.assertIn("Synthetic runner stderr", log)
        self.assertFalse((self.qm / ".quarc_shell_recovery.json").exists())

    def test_launch_failure_has_logs_and_no_hardware_recovery_marker(self):
        data = read_json(self.settings)
        data["python_executable"] = str(self.root / "missing-python")
        write_json(self.settings, data)
        result = self.invoke()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["code"], "launch_error")
        self.assertEqual(result["cleanup"]["status"], "not_needed")
        self.assertTrue(Path(result["log_path"]).is_file())
        self.assertFalse((self.qm / ".quarc_shell_recovery.json").exists())

    def test_real_worker_reservation_and_early_failure_handshake(self):
        source = Path(adapter.__file__).resolve().parent
        for name in ("runner.py", "_bridge.py", "_experiment.py", "_source_fingerprints.py"):
            shutil.copyfile(source / name, self.package / name)
        result = self.invoke()
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["errors"][0]["code"], "missing_path")
        report = read_json(self.platform / "lab_reports/offline_adapter/report.json")
        self.assertTrue(report["configuration"]["adapter"]["manifest_validated"])
        self.assertEqual(result["cleanup"]["status"], "not_needed")
        self.assertFalse((self.qm / ".quarc_shell_recovery.json").exists())

    def test_invalid_arguments_do_not_launch_or_create_a_run(self):
        with self.assertRaises(ShellError): self.invoke(mode="calibration")
        with self.assertRaises(ShellError): self.invoke(accept_calibration=True)
        self.assertFalse((self.platform / "lab_reports").exists())

    def test_reported_failure_preserves_worker_error_without_false_success(self):
        self.behavior.write_text("reported_failure")
        result = self.invoke()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["message"], "Synthetic failure")
        self.assertEqual(result["cleanup"]["status"], "completed")
        self.assertFalse((self.qm / ".quarc_shell_recovery.json").exists())

    def test_calibration_acceptance_both_choices(self):
        for accept in (False, True):
            with self.subTest(accept=accept), patch.object(adapter, "__file__", str(self.package / "adapter.py")), patch.object(adapter, "_new_run_id", return_value=f"cal_{accept}"):
                result = adapter.run_experiment(self.settings, mode="calibration", shots=2, accept_calibration=accept)
                self.assertEqual(result["status"], "succeeded", result)
                self.assertIs(result["calibration"]["selected_for_future_runs"], accept)

    def test_rectangular_target_is_accepted_in_both_modes(self):
        self.behavior.write_text("target_21x10")
        for mode in ("rearrangement", "calibration"):
            with self.subTest(mode=mode), patch.object(adapter, "__file__", str(self.package / "adapter.py")), patch.object(adapter, "_new_run_id", return_value=f"rectangular_{mode}"):
                result = adapter.run_experiment(self.settings, mode=mode, shots=2,
                                               accept_calibration=False if mode == "calibration" else None)
                self.assertEqual(result["status"], "succeeded", result)
                self.assertEqual(result["target"], {"rows": 21, "columns": 10, "sites": 210})

    def test_untrustworthy_results_fail_and_retain_original_report(self):
        behaviors = ["malformed", "no_manifest", "wrong_id", "bad_shape", "non_binary", "missing_output",
                     "truncated", "crash", "contradictory_exit", "incomplete_cleanup", "bad_provenance", "bad_target"]
        for behavior in behaviors:
            with self.subTest(behavior=behavior), patch.object(adapter, "__file__", str(self.package / "adapter.py")), patch.object(adapter, "_new_run_id", return_value=behavior):
                self.behavior.write_text(behavior)
                result = adapter.run_experiment(self.settings, mode="rearrangement", shots=2)
                self.assertEqual(result["status"], "failed", result)
                self.assertEqual(result["errors"][0]["code"], "output_error")
                self.assertEqual(result["cleanup"]["status"], "unknown")
                self.assertTrue((self.platform / "lab_reports" / behavior / "runner_report.raw.json").exists())

    def test_wrong_calibration_acceptance_is_rejected(self):
        self.behavior.write_text("wrong_acceptance")
        result = self.invoke(mode="calibration", accept_calibration=False)
        self.assertEqual(result["status"], "failed")
        self.assertIn("acceptance", result["errors"][0]["message"])

    def test_timeout_forces_unresponsive_process_and_records_unknown_state(self):
        self.behavior.write_text("hang")
        data = read_json(self.settings) | {"run_timeout_seconds": 0.3}
        write_json(self.settings, data)
        with patch.object(adapter, "CLEANUP_GRACE_SECONDS", 0.05):
            result = self.invoke()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][0]["code"], "execution_timeout")
        report = read_json(self.platform / "lab_reports/offline_adapter/report.json")
        self.assertTrue(report["configuration"]["adapter"]["forced_termination"])
        self.assertTrue((self.qm / ".quarc_shell_recovery.json").exists())

    def test_caller_interruption_terminates_local_child(self):
        self.behavior.write_text("hang")
        original = subprocess.Popen
        children = []
        def launch(*args, **kwargs):
            process = original(*args, **kwargs)
            children.append(process)
            wait = process.wait
            first = True
            def interrupted_wait(*args, **kwargs):
                nonlocal first
                if first:
                    first = False
                    raise KeyboardInterrupt()
                return wait(*args, **kwargs)
            process.wait = interrupted_wait
            return process
        with patch.object(adapter.subprocess, "Popen", side_effect=launch), patch.object(adapter, "CLEANUP_GRACE_SECONDS", 0.05):
            result = self.invoke()
        self.assertEqual(result["status"], "interrupted")
        self.assertEqual(result["errors"][0]["code"], "interrupted")
        self.assertIsNotNone(children[0].poll())

    def test_run_id_collision_does_not_replace_previous_results(self):
        self.invoke()
        path = self.platform / "lab_reports/offline_adapter/report.json"
        original = path.read_bytes()
        with self.assertRaises(ShellError): self.invoke()
        self.assertEqual(path.read_bytes(), original)

    def test_log_copy_failure_updates_both_results(self):
        original = adapter.atomic_bytes
        def write(path, data):
            if Path(path).name == "execution.log" and self.qm in Path(path).parents:
                raise OSError("synthetic local log-copy failure")
            return original(path, data)
        with patch.object(adapter, "atomic_bytes", side_effect=write):
            result = self.invoke()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["errors"][-1]["code"], "report_error")
        self.assertEqual(read_json(Path(result["run_dir"]) / "result.json"), result)
        self.assertEqual(read_json(self.platform / "lab_reports/offline_adapter/report.json")["result"], result)
        self.assertIn("synthetic local log-copy failure", Path(result["log_path"]).read_text())

    def test_example_runs_from_another_working_directory(self):
        source = Path(adapter.__file__).resolve().parents[1] / "examples/run_rearrangement.py"
        destination = self.platform / "examples/run_rearrangement.py"
        destination.parent.mkdir()
        shutil.copyfile(source, destination)
        result = subprocess.run([sys.executable, str(destination), "--settings", str(self.settings),
                                 "--mode", "rearrangement", "--shots", "2"], cwd=self.root,
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["status"], "succeeded")
        self.assertIn("mode=rearrangement, shots=2", result.stderr)
        missing_choice = subprocess.run([sys.executable, str(destination), "--settings", str(self.settings),
                                         "--mode", "calibration", "--shots", "2"], cwd=self.root,
                                        capture_output=True, text=True)
        self.assertEqual(missing_choice.returncode, 2)
        self.assertIn("--accept-calibration or --reject-calibration", missing_choice.stderr)


if __name__ == "__main__":
    unittest.main()
