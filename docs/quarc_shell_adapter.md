# Using the local Quarc shell

The adapter and connected example submit calibration or rearrangement requests
to the local runner. All execution and scientific outputs stay on the lab PC.
The caller and worker can use the same Python environment or different ones;
the worker uses the executable named in the installation settings. No network
service, SSH connection, or automatic Git transfer is introduced.

These components have offline checks, not hardware acceptance. A valid lab
installation/request can launch the real existing experiment. The current
baseline is a 21×21 grid and filled 21×10 target (210 sites); the legacy
centered 7×7 target is also accepted. Circuit/gate integration remains future work.

## 1. Prepare installation settings

Keep local installation settings outside `lab_reports/` and version control.
Replace these example paths with the installed locations:

```json
{
  "python_executable": "/srv/neutral-atoms/qm-env/bin/python",
  "qm_checkout": "/srv/neutral-atoms/customer-cqt-wilkowski",
  "lab_checkout": "/srv/neutral-atoms/cqt-naa",
  "run_timeout_seconds": null
}
```

Use the Python executable that runs the existing QM workflow, preserving the
virtual-environment path. Paths containing spaces are supported; Python is
started with an argument list rather than a shell command string. No environment
activation command is required. The package runs from this platform checkout;
the runner guide describes required QM/lab revisions and existing services.

`run_timeout_seconds` is optional. If set, the adapter enforces it across worker
startup and execution; the worker also receives it for its own execution timer.
Null does not invent a new hardware deadline; existing experiment deadlines and
operator cancellation still apply.

## 2. Use the example caller

From the platform checkout, submit a rearrangement request:

```bash
python examples/run_rearrangement.py \
  --settings /srv/neutral-atoms/settings/lab.json \
  --mode rearrangement \
  --shots 10
```

Capture frames and train a new classifier without selecting it for future runs:

```bash
python examples/run_rearrangement.py \
  --settings /srv/neutral-atoms/settings/lab.json \
  --mode calibration \
  --shots 100 \
  --reject-calibration
```

Replace `--reject-calibration` with `--accept-calibration` to select the new bundle
after successful training/verification. Calibration requires one explicit
accept/reject flag; those flags are not used in rearrangement mode. Calibration
does not automatically start a sort afterward. Each invocation gets a new run ID.

The example reports the requested controls on stderr and prints the structured
final result on stdout. Detailed experiment output is captured in its log.
Exit codes are 0 for success, 1 for a reported failure, 130 for interruption,
and 2 for invalid arguments/settings or an unrecoverable diagnostic-file error.
The example can also be invoked by its absolute path from another working folder.

## 3. Call the adapter from Python

With the platform checkout available for imports:

```python
from quarc_shell import run_experiment

result = run_experiment(
    "/srv/neutral-atoms/settings/lab.json",
    mode="rearrangement",
    shots=10,
)
print(result["status"])
print(result["log_path"])
```

For calibration use `mode="calibration"` and supply
`accept_calibration=True` or `False` explicitly. There is no implicit acceptance
choice for calibration. Invalid request/settings values raise `ShellError`
before launch. Execution and interpreter-launch failures return a failed result
with diagnostic paths. Filesystem failures that prevent final reporting can
raise an error to the caller; the implementation cannot guarantee a saved report
on an unwritable disk.

This is a synchronous call: it returns when the worker has exited and the
adapter has checked its report. It does not import Qibo, NumPy, Quarc, Observe,
or instrument drivers in the calling program. The adapter itself uses the Python
standard library; the worker still needs the existing lab dependencies.

## 4. Requests, results, and logs

Before starting the worker, the adapter reserves:

```text
<platform_checkout>/lab_reports/<run_id>/
  request.json
  execution.log
  report.json
```

The initial report contains the request and `result: null`, meaning launch is
pending. It is not a final result. The runner claims that reservation and writes
its full report. Both caller and worker output append to the same portable log,
so a missing executable, startup error, or process crash has diagnostic context.

After process exit, the adapter verifies the report version, identity, requested
controls, final status, exit-code agreement, timestamps, cleanup state, and
required outputs. Successful rearrangement requires readable measured initial
and final NPY arrays of shape `(shots, 21, 21)` containing binary values. This
check is implemented without importing NumPy into the caller. Successful
calibration requires a produced bundle reference/files and an acceptance outcome
consistent with the request. Classifier correctness still depends on the worker
and lab validation.

An exit code of zero alone is not success. A malformed/missing manifest, a
contradictory status, or missing/invalid required outputs becomes a failed result.
The original worker report is retained locally as `runner_report.raw.json` when
possible. Available worker errors are also in the log.

The adapter synchronizes its final status and complete log into the invocation's
full local record when the worker supplied a valid record directory. The full
record lives under the existing QM `observe-work/data_local/shell_runs/` root;
scientific arrays and images remain in the experiment output folder referenced
by the report. No files are located by guessing which experiment folder is newest.

Only `execution.log` and `report.json` are eligible for Git tracking under the
report-directory rules. Lab staff explicitly commit/push those files; developers
pull them for diagnosis. `request.json`, raw reports, runner claims, settings,
images, arrays, full snapshots, and bundles are not included in that Git handoff.
Pulling a report does not transfer files named by its lab-local paths.

## 5. Timeouts and cancellation

Ctrl-C asks the adapter to send SIGTERM to its dedicated local worker process
group. A configured deadline does the same. The adapter allows 30 seconds for
the worker's cleanup, then force-terminates the local group if necessary. It
waits for local process exit and records whether forced termination was used.

The adapter never sends a new hardware experiment, flushes the ARTIQ queue, or
claims that killing Python stopped instruments. The runner is responsible for
attempting cleanup of its known QM job and ARTIQ RID. An unknown/untrustworthy
final state is reported as such. The adapter preserves an existing recovery
journal or creates a `runner_exit_unknown` marker under the selected QM checkout
when possible. A new run is blocked until an operator resolves that state.

See the [runner recovery procedure](quarc_shell_runner.md) before clearing a
journal/marker. If the filesystem prevented writing that marker, the warning in
the portable report still requires operator verification before another run.
No automatic experiment retries or automatic Git operations occur.

## 6. Offline checks and remaining lab validation

Adapter tests require only Python's standard library:

```bash
python -m unittest discover -s _tests -p test_quarc_shell_adapter.py -v
```

They launch synthetic worker processes in temporary checkouts and verify normal
results, both calibration choices, missing interpreters, malformed reports,
invalid/truncated occupation data, output loss, abnormal exit, cancellation,
forced termination, and the example caller. An additional real-worker subprocess
check verifies the initial-report handshake and early setup failure, without
hardware dependencies or access to instruments.

The combined shell tests also need NumPy and PyYAML for the runner's synthetic
experiment checks:

```bash
python -m unittest discover -s _tests -p 'test_quarc_shell_*.py' -v
```

These checks do not demonstrate installed Quarc/bundle API compatibility,
camera/ARTIQ synchronization, cancellation of actual instrument jobs, or physical
atom transport. Those require the later lab validation step. The future
circuit-facing layer is outside the current operation adapter.
