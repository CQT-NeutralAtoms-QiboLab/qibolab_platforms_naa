"""Synchronous, local-file interface to the existing experiment runner."""

import ast
from datetime import datetime, timezone
import math
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import threading
import uuid

from ._files import atomic_bytes, read_json, write_json
from .contracts import Request, Settings, ShellError

CLEANUP_GRACE_SECONDS = 30
KINDS = {"occupation_before", "occupation_after", "occupation_all_images", "frames", "plots", "timing", "classifier_bundle"}
RESULT_FIELDS = {
    "schema_version", "run_id", "mode", "status", "requested_shots", "completed_shots",
    "started_at", "finished_at", "run_dir", "log_path", "geometry", "target", "artifacts",
    "calibration", "cleanup", "warnings", "errors",
}


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _new_run_id():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ_") + uuid.uuid4().hex[:12]


def _require(condition, message):
    if not condition:
        raise ShellError("output_error", "collection", message)


def _occupation(path, shape):
    """Read standard numeric NPY outputs without importing NumPy in the caller."""
    try:
        with path.open("rb") as stream:
            _require(stream.read(6) == b"\x93NUMPY", f"Not an NPY occupation array: {path}")
            version = stream.read(2)
            _require(version in (b"\x01\x00", b"\x02\x00", b"\x03\x00"), f"Unsupported NPY version: {path}")
            width = 2 if version[0] == 1 else 4
            raw_length = stream.read(width)
            _require(len(raw_length) == width, f"Truncated NPY header: {path}")
            length = int.from_bytes(raw_length, "little")
            _require(0 < length <= 1048576, f"Invalid NPY header length: {path}")
            header = ast.literal_eval(stream.read(length).decode("utf-8" if version[0] == 3 else "latin1"))
            _require(isinstance(header, dict) and header.get("shape") == shape
                     and type(header.get("fortran_order")) is bool, f"Occupation array shape/header mismatch: {path}")
            dtype = re.fullmatch(r"([<>=|])([biuf])([1248])", str(header.get("descr")))
            _require(dtype is not None, f"Unsupported or unsafe occupation dtype: {path}")
            endian, kind, size = dtype.groups()
            size = int(size)
            codes = {("b", 1): "?", ("i", 1): "b", ("i", 2): "h", ("i", 4): "i", ("i", 8): "q",
                     ("u", 1): "B", ("u", 2): "H", ("u", 4): "I", ("u", 8): "Q", ("f", 4): "f", ("f", 8): "d"}
            _require((kind, size) in codes and (endian != "|" or size == 1), f"Invalid occupation dtype: {path}")
            count = math.prod(shape)
            _require(path.stat().st_size - stream.tell() == count * size, f"Truncated/extra occupation data: {path}")
            code = (endian if endian in "<>" else "=") + codes[kind, size]
            while count:
                number = min(count, 8192)
                data = stream.read(number * size)
                _require(len(data) == number * size, f"Truncated occupation data: {path}")
                _require(all(value[0] in (0, 1) for value in struct.iter_unpack(code, data)), f"Non-binary occupation data: {path}")
                count -= number
    except ShellError:
        raise
    except (OSError, ValueError, SyntaxError, TypeError, struct.error) as error:
        raise ShellError("output_error", "collection", f"Cannot validate occupation array {path}: {error}") from error


def _absolute(value):
    return isinstance(value, str) and Path(value).is_absolute()


def _validate_report(report, request, settings, portable, returncode):
    _require(type(returncode) is int, "Runner has not exited with a known status.")
    _require(isinstance(report, dict) and type(report.get("schema_version")) is int and report.get("schema_version") == 1
             and report.get("request") == request.as_dict(), "Runner report identity/request mismatch.")
    Request.parse(report["request"])
    _require(all(isinstance(report.get(name), dict) for name in ("repositories", "environment", "configuration"))
             and isinstance(report.get("file_changes"), list), "Runner report is missing provenance sections.")
    result = report.get("result")
    _require(isinstance(result, dict) and RESULT_FIELDS <= result.keys(), "Runner did not produce a complete result manifest.")
    _require(type(result["schema_version"]) is int and result["schema_version"] == 1
             and result["run_id"] == request.run_id and result["mode"] == request.mode
             and type(result["requested_shots"]) is int and result["requested_shots"] == request.shots,
             "Runner result does not match the request.")
    _require(result["status"] in ("succeeded", "failed", "interrupted"), "Invalid runner result status.")
    _require((returncode == 0) == (result["status"] == "succeeded"), "Runner exit code contradicts its result status.")
    count = result["completed_shots"]
    _require(count is None or type(count) is int and 0 <= count <= request.shots, "Invalid completed-shot count.")
    for field in ("started_at", "finished_at"):
        try:
            value = datetime.fromisoformat(result[field].replace("Z", "+00:00"))
            _require(value.utcoffset() is not None and value.utcoffset().total_seconds() == 0, "Result timestamps must be UTC.")
        except (AttributeError, TypeError, ValueError) as error:
            raise ShellError("output_error", "collection", f"Invalid {field} timestamp.") from error
    _require(datetime.fromisoformat(result["finished_at"].replace("Z", "+00:00")) >= datetime.fromisoformat(result["started_at"].replace("Z", "+00:00")), "Result finishes before its start timestamp.")
    cleanup = result["cleanup"]
    _require(isinstance(cleanup, dict) and cleanup.get("status") in ("not_needed", "completed", "incomplete", "unknown"), "Invalid cleanup status.")
    _require(isinstance(result["warnings"], list) and all(isinstance(x, str) for x in result["warnings"]), "Invalid warning list.")
    _require(isinstance(result["errors"], list) and all(isinstance(x, dict) and all(isinstance(x.get(k), str) for k in ("code", "stage", "message")) for x in result["errors"]), "Invalid error list.")
    run_dir = settings.qm_checkout / "observe-work/data_local/shell_runs" / request.run_id
    _require(result["run_dir"] is None or _absolute(result["run_dir"]) and Path(result["run_dir"]).resolve() == run_dir.resolve(), "Unexpected runner record directory.")
    allowed_logs = {(portable / "execution.log").resolve(), (run_dir / "execution.log").resolve()}
    _require(_absolute(result["log_path"]) and Path(result["log_path"]).resolve() in allowed_logs, "Unexpected runner log path.")
    _require(isinstance(result["artifacts"], list), "Invalid artifact list.")
    for artifact in result["artifacts"]:
        _require(isinstance(artifact, dict) and artifact.get("kind") in KINDS and _absolute(artifact.get("path")), "Invalid artifact entry.")
    if result["status"] != "succeeded":
        _require(bool(result["errors"]), "A failed/interrupted result must explain its failure.")
        return result
    _require(not result["errors"] and cleanup["status"] in ("completed", "not_needed")
             and count == request.shots and result["run_dir"] is not None, "Incomplete workflow reported as successful.")
    _require(result["geometry"] == {"rows": 21, "columns": 21} and result["target"] == {"rows": 7, "columns": 7, "sites": 49}, "Unexpected successful grid/target.")
    for artifact in result["artifacts"]:
        _require(Path(artifact["path"]).exists(), f"Reported output is missing: {artifact['path']}")
    if request.mode == "rearrangement":
        _require(result["calibration"] is None, "Rearrangement returned a calibration outcome.")
        for kind in ("occupation_before", "occupation_after"):
            matches = [x for x in result["artifacts"] if x["kind"] == kind]
            _require(len(matches) == 1, f"Expected one measured {kind} array.")
            _occupation(Path(matches[0]["path"]), (request.shots, 21, 21))
    else:
        calibration = result["calibration"]
        _require(isinstance(calibration, dict) and calibration.get("accept_requested") is request.accept_calibration
                 and calibration.get("selected_for_future_runs") is request.accept_calibration,
                 "Calibration acceptance does not match the request.")
        produced = calibration.get("produced_bundle_path")
        _require(_absolute(produced), "Calibration did not identify its produced bundle.")
        bundle = Path(produced)
        _require((bundle / "manifest.json").is_file() and (bundle / "atom_map.txt").is_file(), "Produced calibration bundle files are unavailable.")
        read_json(bundle / "manifest.json")
        active = calibration.get("active_bundle_path")
        expected = produced if request.accept_calibration else calibration.get("previous_bundle_path")
        _require(active == expected, "Calibration selected an unexpected bundle.")
        _require(any(x["kind"] == "classifier_bundle" and Path(x["path"]).resolve() == bundle.resolve() for x in result["artifacts"]), "Produced bundle is missing from artifacts.")
    return result


def _terminate(process):
    """Signal only the dedicated local runner session, never instrument jobs."""
    if process.poll() is not None:
        return False
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN) if threading.current_thread() is threading.main_thread() else None
    try:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return False
        try:
            process.wait(timeout=CLEANUP_GRACE_SECONDS)
            return False
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            return True
    finally:
        if previous is not None:
            signal.signal(signal.SIGINT, previous)


def _uncertain_recovery(settings, request, result):
    """Do not let a crashed worker's missing journal imply safe hardware state."""
    journal = settings.qm_checkout / ".quarc_shell_recovery.json"
    try:
        with journal.open("x") as stream:
            import json
            json.dump({"run_id": request.run_id, "state": "runner_exit_unknown", "yaml_path": str(settings.lab_checkout / "experiments/tof_tweezer/tof_tweezer_sequence.yaml"),
                       "message": "Runner did not return a trustworthy final record. Verify QM/ARTIQ state and inspect run snapshots before recovery."}, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        pass  # Keep the worker's original journal and its restoration evidence.
    except OSError as error:
        result["warnings"].append(f"Could not create recovery marker {journal}: {error}. Operator verification is required before another run.")


def run_experiment(settings_path, *, mode, shots, accept_calibration=None):
    """Run one local workflow and return its validated result dictionary.

    Invalid arguments/settings raise ShellError before launch. Execution/launch
    failures return a failed result with portable logs. Calibration requires an
    explicit acceptance choice. This synchronous call can be cancelled by Ctrl-C.
    """
    if mode == "calibration" and accept_calibration is None:
        raise ShellError("invalid_request", "validation", "Calibration requires an explicit accept_calibration=True or False.")
    request = Request.parse({"schema_version": 1, "run_id": _new_run_id(), "mode": mode, "shots": shots,
                             "accept_calibration": False if accept_calibration is None else accept_calibration})
    settings_path = Path(settings_path).resolve()
    try:
        settings = Settings.parse(read_json(settings_path))
    except (OSError, ValueError, TypeError) as error:
        raise ShellError("configuration_error", "setup", f"Cannot read installation settings: {error}") from error
    root = Path(__file__).resolve().parents[1]
    portable = root / "lab_reports" / request.run_id
    try:
        portable.mkdir(parents=True)
    except FileExistsError as error:
        raise ShellError("run_conflict", "setup", f"Run ID already exists: {portable}") from error
    request_path, report_path, log_path = [portable / name for name in ("request.json", "report.json", "execution.log")]
    started = _now()
    report = {"schema_version": 1, "request": request.as_dict(), "result": None,
              "repositories": {}, "environment": {"adapter_python_executable": os.sys.executable, "python_executable": str(settings.python_executable)},
              "configuration": {"settings_path": str(settings_path)}, "file_changes": []}
    write_json(request_path, request.as_dict())
    write_json(report_path, report)
    process, reason, forced = None, None, False
    with log_path.open("a", buffering=1, encoding="utf-8") as log:
        print(f"Adapter reserved run {request.run_id} at {started}", file=log)
        try:
            process = subprocess.Popen([str(settings.python_executable), "-u", "-m", "quarc_shell.runner",
                                        "--request", str(request_path), "--settings", str(settings_path)],
                                       cwd=root, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                process.wait(timeout=settings.run_timeout_seconds)
            except subprocess.TimeoutExpired:
                reason = ShellError("execution_timeout", "execution", "Adapter execution deadline exceeded.")
                forced = _terminate(process)
            except KeyboardInterrupt:
                reason = ShellError("interrupted", "execution", "Caller interrupted the runner.")
                forced = _terminate(process)
        except OSError as error:
            reason = ShellError("launch_error" if process is None else "execution_error", "setup" if process is None else "execution", f"Could not launch/manage selected Python: {error}")

        valid = False
        try:
            worker_report = read_json(report_path)
            result = _validate_report(worker_report, request, settings, portable, process.returncode if process else None)
            report, valid = worker_report, True
        except (ShellError, OSError, ValueError, TypeError, KeyError) as error:
            if report_path.is_file():
                atomic_bytes(portable / "runner_report.raw.json", report_path.read_bytes())
            message = str(error)
            failure = reason or ShellError("output_error", "collection", f"Runner returned no trustworthy final manifest: {message}")
            result = {
                "schema_version": 1, "run_id": request.run_id, "mode": request.mode,
                "status": "interrupted" if failure.code == "interrupted" else "failed",
                "requested_shots": request.shots, "completed_shots": None,
                "started_at": started, "finished_at": _now(), "run_dir": None, "log_path": str(log_path),
                "geometry": None, "target": None, "artifacts": [], "calibration": None,
                "cleanup": {"status": "unknown" if process else "not_needed", "message": "Runner final state unavailable." if process else None},
                "warnings": [], "errors": [failure.record()],
            }
            if reason:
                result["warnings"].append(message)
            report["result"] = result
        if reason and valid:
            result["status"] = "interrupted" if reason.code == "interrupted" else "failed"
            result["errors"].insert(0, reason.record())
            result["finished_at"] = _now()
        if process and (forced or not valid):
            result["cleanup"] = {"status": "unknown", "message": "Worker ended without confirmed cleanup; operator recovery required."}
            _uncertain_recovery(settings, request, result)
        report["configuration"]["adapter"] = {"runner_exit_code": process.returncode if process else None,
                                                  "forced_termination": forced, "manifest_validated": valid}
        print(f"Adapter finished: {result['status']}", file=log)
        for error in result["errors"]:
            print(f"[{error['stage']}/{error['code']}] {error['message']}", file=log)
    report["result"] = result
    write_json(report_path, report)
    # Synchronize only a record directory proven to belong to this invocation.
    local = settings.qm_checkout / "observe-work/data_local/shell_runs" / request.run_id
    if valid and result["run_dir"] is not None and local.is_dir():
        try:
            write_json(local / "result.json", result)
            atomic_bytes(local / "execution.log", log_path.read_bytes())
        except OSError as error:
            failure = ShellError("report_error", "reporting", f"Cannot synchronize local record {local}: {error}")
            result["status"] = "failed" if result["status"] != "interrupted" else "interrupted"
            result["errors"].append(failure.record())
            result["log_path"] = str(log_path)
            with log_path.open("a", encoding="utf-8") as log:
                print(f"[reporting/report_error] {failure}", file=log)
            try:
                write_json(local / "result.json", result)
            except OSError as secondary:
                result["warnings"].append(f"Local result could not be updated after reporting failure: {secondary}")
            write_json(report_path, report)
    return result
