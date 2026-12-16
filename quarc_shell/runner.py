"""Execute one supported QM workflow in a dedicated local Python process.

Use python -m quarc_shell.runner --request request.json --settings lab.json.
Hardware dependencies are imported only after request/source validation.
"""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import traceback
import uuid

from ._bridge import Bridge, check_sources
from ._experiment import Experiment
from ._files import ShotTransaction, atomic_bytes, checkout_lock, digest, read_json, write_json
from .contracts import Request, RUN_ID, SCHEMA_VERSION, Settings, ShellError


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Interrupted(BaseException):
    pass


@contextmanager
def signals(timeout):
    def interrupt(number, frame):
        if number == signal.SIGALRM:
            raise ShellError("execution_timeout", "execution", "Configured execution deadline exceeded.")
        raise Interrupted(f"Received signal {number}.")
    previous = {sig: signal.signal(sig, interrupt) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGALRM)}
    old_timer = signal.setitimer(signal.ITIMER_REAL, timeout or 0)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        signal.setitimer(signal.ITIMER_REAL, *old_timer)


@contextmanager
def execution_log(path):
    """Capture Python and native/subprocess stdout/stderr, not only print()."""
    old_stdout, old_stderr = sys.stdout, sys.stderr
    old_stdout.flush()
    old_stderr.flush()
    saved = [os.dup(1), os.dup(2)]
    with path.open("a", buffering=1, encoding="utf-8") as stream:
        try:
            os.dup2(stream.fileno(), 1)
            os.dup2(stream.fileno(), 2)
            sys.stdout = sys.stderr = stream
            yield
        finally:
            stream.flush()
            sys.stdout, sys.stderr = old_stdout, old_stderr
            for target, source in zip((1, 2), saved):
                os.dup2(source, target)
                os.close(source)


def repository(path):
    def git(*args):
        value = subprocess.run(["git", "-C", str(path), *args], text=True, capture_output=True, timeout=5)
        return value.stdout.strip() if value.returncode == 0 else None
    try:
        changes = git("status", "--porcelain", "--untracked-files=no")
        return {"path": str(path), "branch": git("branch", "--show-current"), "commit": git("rev-parse", "HEAD"),
                "tracked_modifications": bool(changes) if changes is not None else None}
    except (OSError, subprocess.SubprocessError):
        return {"path": str(path), "branch": None, "commit": None, "tracked_modifications": None}


class Session(Experiment):
    def __init__(self, request_path, settings_path, platform_root):
        self.request_path, self.settings_path = Path(request_path), Path(settings_path)
        self.platform_root = Path(platform_root).resolve()
        self.request = self.settings = self.transaction = None
        self.run_dir = self.journal = None
        self.stage = "validation"
        self.snapshots = []
        self.result = {
            "schema_version": SCHEMA_VERSION, "run_id": None, "mode": None, "status": "failed",
            "requested_shots": None, "completed_shots": None, "started_at": now(), "finished_at": None,
            "run_dir": None, "log_path": None, "geometry": None, "target": None, "artifacts": [],
            "calibration": None, "cleanup": {"status": "not_needed", "message": None}, "warnings": [], "errors": [],
        }
        self.report = {"schema_version": 1, "request": None, "result": self.result, "repositories": {},
                       "environment": {}, "configuration": {}, "file_changes": []}
        self.init_experiment()

    def error(self, error, stage=None):
        if isinstance(error, ShellError):
            record = error.record()
        else:
            where = stage or self.stage
            defaults = {"execution": "execution_error", "collection": "output_error", "cleanup": "cleanup_error", "reporting": "report_error"}
            code = defaults.get(where, "internal_error")
            if isinstance(error, ImportError):
                code = "missing_dependency"
            elif isinstance(error, FileNotFoundError) and where in ("setup", "validation"):
                code = "missing_path"
            elif isinstance(error, (ValueError, KeyError, TypeError)) and where == "setup":
                code = "configuration_error"
            record = {"code": code, "stage": where, "message": f"{type(error).__name__}: {error}"}
        self.result["errors"].append(record)
        if self.result["status"] != "interrupted":
            self.result["status"] = "failed"
        print(f"ERROR [{record['stage']}/{record['code']}]: {record['message']}", file=sys.stderr)

    def reserve_report(self):
        try:
            raw = read_json(self.request_path)
        except (OSError, ValueError):
            raw = None
        candidate = raw.get("run_id") if isinstance(raw, dict) else None
        run_id = candidate if isinstance(candidate, str) and RUN_ID.fullmatch(candidate) else f"invalid_{uuid.uuid4().hex}"
        self.result["run_id"] = run_id
        self.portable = self.platform_root / "lab_reports" / run_id
        try:
            self.portable.mkdir(parents=True)
        except FileExistsError:
            # The adapter reserves its initial report before starting Python.
            try:
                prior = read_json(self.portable / "report.json")
                reserved = prior.get("request") == raw and prior.get("result") is None
            except (OSError, ValueError):
                reserved = False
            if not reserved:
                raise ShellError("run_conflict", "setup", f"Report directory already exists: {self.portable}")
        try:
            with (self.portable / ".runner.claim").open("x") as stream:
                stream.write(str(os.getpid()))
        except FileExistsError as error:
            raise ShellError("run_conflict", "setup", f"Run ID already claimed: {run_id}") from error
        self.log_path = self.portable / "execution.log"
        self.result["log_path"] = str(self.log_path)
        if self.request_path.is_file():
            atomic_bytes(self.portable / "request.raw.json", self.request_path.read_bytes())
        write_json(self.portable / "report.json", self.report)

    def setup(self):
        try:
            self.request = Request.parse(read_json(self.request_path))
        except (OSError, ValueError, TypeError) as error:
            raise ShellError("invalid_request", "validation", f"Cannot read request: {error}") from error
        self.report["request"] = self.request.as_dict()
        if self.request.run_id != self.result["run_id"]:
            raise ShellError("invalid_request", "validation", "Request identity changed while the runner was starting.")
        self.result.update(mode=self.request.mode, requested_shots=self.request.shots)
        self.stage = "setup"
        try:
            self.settings = Settings.parse(read_json(self.settings_path))
        except (OSError, ValueError, TypeError) as error:
            raise ShellError("configuration_error", "setup", f"Cannot read installation settings: {error}") from error
        if self.settings.python_executable != Path(os.path.abspath(sys.executable)):
            raise ShellError("configuration_error", "setup", "Runner must use settings.python_executable; it will not relaunch itself.")
        self.work = self.settings.qm_checkout / "observe-work"
        if not self.work.is_dir() or not self.settings.lab_checkout.is_dir():
            raise ShellError("missing_path", "setup", "QM observe-work directory or lab checkout is missing.")
        self.yaml_path = self.settings.lab_checkout / "experiments/tof_tweezer/tof_tweezer_sequence.yaml"
        self.data_path = self.work / "configuration/DATA_CONFIG_CQT.json"
        self.camera_path = self.work / "configuration/TELEDYNE_CONFIG_CQT_21x21.json"
        self.journal = self.settings.qm_checkout / ".quarc_shell_recovery.json"
        for label, path in [("platform", self.platform_root), ("qm", self.settings.qm_checkout), ("lab", self.settings.lab_checkout)]:
            self.report["repositories"][label] = repository(path)
        self.report["environment"] = {"python_executable": sys.executable, "python_version": sys.version,
                                      "working_directory": str(self.work), "previous_CURRENT_ENV": os.environ.get("CURRENT_ENV")}
        versions = {}
        for name in ["qibo", "qibolab", "quarc", "quarc-observe", "qm-qua", "sipyco"]:
            try:
                versions[name] = importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                versions[name] = None
        self.report["environment"]["packages"] = versions
        unavailable = [name for name, version in versions.items() if version is None]
        if unavailable:
            self.result["warnings"].append("Package versions unavailable: " + ", ".join(unavailable))
        self.report["configuration"]["source_hashes"] = check_sources(self.settings.qm_checkout, self.settings.lab_checkout)
        run_dir = self.work / "data_local/shell_runs" / self.request.run_id
        try:
            run_dir.mkdir(parents=True)
        except FileExistsError as error:
            raise ShellError("run_conflict", "setup", f"Run directory already exists: {run_dir}") from error
        self.run_dir = run_dir
        self.result.update(run_dir=str(self.run_dir), log_path=str(self.run_dir / "execution.log"))
        atomic_bytes(self.run_dir / "request.json", self.request_path.read_bytes())

    def update_journal(self, state):
        if self.transaction:
            self.transaction.record.update(state=state, artiq_rid=self.rid,
                                           deployment_attempted=self.deploy_attempted, artiq_attempted=self.artiq_attempted)
            write_json(self.journal, self.transaction.record)

    def snapshot(self):
        paths = [self.data_path, self.camera_path, self.yaml_path,
                 self.work / "configuration/OPX_CQT.py", self.work / "app/impl/aod_move_experiment.py",
                 self.work / "configuration/x_amplitude_calibration_coefs.csv",
                 self.work / "configuration/y_amplitude_calibration_coefs.csv",
                 self.settings.lab_checkout / "experiments/runners/experiments.yaml",
                 self.settings.lab_checkout / "experiments/runners/launcher_config.yaml"]
        for i, path in enumerate(paths):
            before = path.read_bytes()
            saved = self.run_dir / "inputs" / f"{i:02d}_{path.name}"
            atomic_bytes(saved, before)
            self.snapshots.append((path, saved, digest(before)))
        if self.previous_bundle and (self.previous_bundle / "manifest.json").is_file():
            atomic_bytes(self.run_dir / "inputs/bundle_manifest.json", (self.previous_bundle / "manifest.json").read_bytes())
        self.report["configuration"]["snapshot_directory"] = str(self.run_dir / "inputs")
        self.report["configuration"]["recovery_journal"] = str(self.journal)

    def file_changes(self):
        for path, saved, before in self.snapshots:
            after = digest(path.read_bytes()) if path.is_file() else None
            temporary = path == self.yaml_path
            if before != after or temporary:
                self.report["file_changes"].append({"path": str(path), "snapshot_path": str(saved),
                    "before_sha256": before, "after_sha256": after,
                    "change_type": "temporary" if temporary else "persistent",
                    "temporary_sha256": digest(self.transaction.temporary) if temporary and self.transaction else None,
                    "restored": before == after if temporary else None})

    def execute(self):
        with checkout_lock(self.settings.qm_checkout), checkout_lock(self.settings.lab_checkout):
            if self.journal.exists():
                raise ShellError("run_conflict", "setup", f"Previous run requires operator recovery: {self.journal}")
            old_dir, old_path = Path.cwd(), sys.path[:]
            old_env = {key: os.environ.get(key) for key in ("CURRENT_ENV", "MPLBACKEND")}
            try:
                os.environ.update(CURRENT_ENV="CQT", MPLBACKEND="Agg")
                self.preflight()
                self.report["configuration"]["source_hashes"] = check_sources(self.settings.qm_checkout, self.settings.lab_checkout)
                bridge = Bridge(self)
                self.namespace = bridge.namespace
                self.snapshot()
                timestamp = datetime.now(timezone.utc)
                self.output_dir = self.work / "data_local" / timestamp.strftime("%Y%m%d") / (timestamp.strftime("%H%M%S") + "_final_tof_sequence_" + self.request.run_id)
                self.output_dir.mkdir(parents=True)
                self.report["configuration"].update(output_directory=str(self.output_dir), effective_mode=self.request.mode,
                                                   effective_shots=self.request.shots,
                                                   source_adaptations=["launcher settings/calls", "TofExperiment lab root"])
                self.transaction = ShotTransaction(self.yaml_path, self.journal, self.request.run_id, self.request.shots)
                self.result["cleanup"] = {"status": "unknown", "message": "Temporary configuration transaction has not completed cleanup."}
                self.transaction.apply()
                self.stage = "execution"
                try:
                    bridge.execute()
                except SystemExit as error:
                    if self.request.mode != "calibration" or error.code not in (None, 0) or self.calibration_bundle is None:
                        raise ShellError("execution_error", "execution", f"Unexpected launcher exit: {error.code}") from error
                self.stage = "collection"
                self.collect()
                self.calibration_outcome()
                self.result["status"] = "succeeded"
            except (Interrupted, KeyboardInterrupt) as error:
                self.result["status"] = "interrupted"
                self.result["errors"].append({"code": "interrupted", "stage": self.stage, "message": str(error)})
                traceback.print_exc()
            except Exception as error:
                self.error(error)
                traceback.print_exc()
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                try:
                    self.settle_hardware()
                    if self.transaction and self.transaction.owns_journal:
                        self.transaction.restore()
                        self.result["cleanup"] = {"status": "completed", "message": None}
                    elif self.transaction:
                        self.result["cleanup"] = {"status": "not_needed", "message": None}
                except (Interrupted, KeyboardInterrupt) as error:
                    self.result["status"] = "interrupted"
                    self.result["errors"].append({"code": "interrupted", "stage": "cleanup", "message": str(error)})
                    self.result["cleanup"] = {"status": "unknown", "message": "Cleanup was interrupted; recovery journal retained."}
                except Exception as error:
                    self.error(error, "cleanup")
                    self.result["cleanup"] = {"status": "incomplete", "message": str(error)}
                try:
                    if self.data_path.exists() and hasattr(self, "previous_bundle"):
                        self.calibration_outcome()
                    self.partial_outputs()
                    self.file_changes()
                except Exception as error:
                    self.error(error, "collection")
                self.report["configuration"]["hardware"] = {
                    "deployment_attempted": self.deploy_attempted, "qm_wait_completed": self.job_completed,
                    "qm_job_stopped": self.job_stopped, "artiq_submission_attempted": self.artiq_attempted,
                    "artiq_rid": self.rid, "artiq_schedule_cleared": self.artiq_finished, "recovery_required": self.journal.exists(),
                }
                if self.artiq_attempted:
                    self.result["warnings"].append("ARTIQ datasets retain the requested values; only the YAML shot setting is restored.")
                os.chdir(old_dir)
                sys.path[:] = old_path
                for name, value in old_env.items():
                    if value is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = value

    def finalize(self):
        self.result["finished_at"] = now()
        destinations = [(self.portable / "report.json", self.report)]
        if self.run_dir:
            destinations.append((self.run_dir / "result.json", self.result))
        for path, value in destinations:
            try:
                write_json(path, value)
            except Exception as error:
                self.error(ShellError("report_error", "reporting", f"Cannot write {path}: {error}"))
        write_json(self.portable / "report.json", self.report)


def run(request_path, settings_path, *, platform_root=None):
    """Execute one request; use a dedicated process, not an active notebook."""
    session = Session(request_path, settings_path, platform_root or Path(__file__).resolve().parents[1])
    session.reserve_report()
    with execution_log(session.log_path):
        print(f"Quarc shell run {session.result['run_id']} started at {session.result['started_at']}")
        try:
            session.setup()
            with signals(session.settings.run_timeout_seconds):
                session.execute()
        except (Interrupted, KeyboardInterrupt) as error:
            session.result["status"] = "interrupted"
            session.result["errors"].append({"code": "interrupted", "stage": session.stage, "message": str(error)})
            traceback.print_exc()
        except Exception as error:
            session.error(error)
            traceback.print_exc()
        finally:
            session.finalize()
        print(f"Run finished: {session.result['status']}")
    if session.run_dir:
        try:
            atomic_bytes(session.run_dir / "execution.log", session.log_path.read_bytes())
        except Exception as error:
            with execution_log(session.log_path):
                session.error(ShellError("report_error", "reporting", f"Cannot copy full log: {error}"))
                session.result["log_path"] = str(session.log_path)
                session.finalize()
    return session.result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", required=True, type=Path)
    parser.add_argument("--settings", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = run(args.request.resolve(), args.settings.resolve())
    except (Exception, KeyboardInterrupt) as error:
        print(f"Runner could not create/finalize its diagnostic record: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"run_id": result["run_id"], "status": result["status"], "log_path": result["log_path"]}))
    return 0 if result["status"] == "succeeded" else 130 if result["status"] == "interrupted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
