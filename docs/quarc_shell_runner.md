# Running the Quarc shell worker

The local runner, adapter, and example caller are implemented. For the normal
caller interface, see the [adapter guide](quarc_shell_adapter.md). This worker executes the
supported QM host experiment; it is not a simulator. Its offline tests use
temporary files and synthetic jobs and do not contact instruments.

## Installation and invocation

Use the Python environment that already runs the QM experiment. The runner
requires Python 3.10 or newer for its own code; the inspected QM project asks for
Python 3.14. Do not install a second set of hardware dependencies solely to run
the shell. `--help` and request validation use the Python standard library.

Create a local settings file outside `lab_reports/`. Example paths below must
be replaced with actual installation paths:

```json
{
  "python_executable": "/srv/neutral-atoms/qm-env/bin/python",
  "qm_checkout": "/srv/neutral-atoms/customer-cqt-wilkowski",
  "lab_checkout": "/srv/neutral-atoms/cqt-naa",
  "run_timeout_seconds": null
}
```

`python_executable` must name the executable used to launch the runner. Preserve
the virtual environment's executable path rather than substituting its resolved
base-interpreter symlink. Paths must be absolute. The optional timeout is in
seconds; null retains the existing experiment deadlines. The runner logs the
effective package versions; it does not infer installed versions from wheel names.

Create a request using the [contract](quarc_shell_contract.md), with a new run ID:

```json
{
  "schema_version": 1,
  "run_id": "lab_run_001",
  "mode": "rearrangement",
  "shots": 10,
  "accept_calibration": false
}
```

From the platform checkout, run:

```bash
/srv/neutral-atoms/qm-env/bin/python -u -m quarc_shell.runner \
  --request /srv/neutral-atoms/requests/lab_run_001.json \
  --settings /srv/neutral-atoms/settings/lab.json
```

The existing ARTIQ master must already be running against the selected lab
checkout's controller repository. Existing Quarc `opx` and `opc` targets, Observe
installation links, camera configuration, and hardware connections are reused.
Do not run a standalone experiment or edit shared configuration concurrently.

The initial supported source revisions are QM `03801c2` and lab `308a532`.
Six adapted/observed source files have checked Python-structure fingerprints.
Comments, whitespace/formatting and defaults replaced by the shell are ignored.
Other instruction changes require compatibility review before configuration
mutation or deployment. Exact file hashes are still recorded. Geometry/configuration
files can evolve independently but must pass the 21×21 grid and supported-target checks.

The reviewed 25 November 2026 lab snapshot is also supported: launcher digest
`e86e214c40408e7c00f48869a404d67a312b849d9a302519883b4c4261a71ae9`
and implementation digest
`a65e60e73a26d314ff698ce46efc8460860b571760788e3f3df0a4a936bb8b7c`.
These files must be updated together; mixed snapshots are rejected. The other
four source pins remain unchanged. Mode, shots, calibration destination and
acceptance still come from the shell request. The new launcher keeps its own
Y-pass disablement and 600-second minimum QM connection timeout; the shell
does not change those lab choices or the new lane sorting implementation.

This snapshot also uses `cached_optimised_phases_2pi` and `multitone_peak` from
`app/impl/aod_slm_transfer_experiment.py`, plus `sort_loss_analysis.py` during
rearrangement analysis. Matching versions must be present in the lab checkout;
reviewing the two pinned experiment files does not validate these dependencies
or actual QUA compilation. Offline reference tests simulate hardware and do
not execute the QUA experiment body.

## Supported December 2026 snapshot

The shell also accepts QM `cqt-dev` commit
`a4aa152666a66e791e8ed4b2b08f8f0e2470f0ce`, reviewed with lab `cqt-dev` commit
`f50126ecba3c92f7046e78f11f164b7f63c6861f`. The sequence file
`final_tof_sequence.py`, its implementation `app/impl/tof_experiment.py`, and
`shared.py` have a new matched structure profile. The lab submission sources
remain unchanged. Other configurations continue through the existing data checks.
The compatibility update adds this reviewed version. The relaxation below also
permits limited edits without registering another byte-for-byte file version.

The current lab YAML supplies two image times, 20 ms and 120 ms. The shell uses
that list to determine capture counts and image rounds; it still temporarily
sets the requested shot count on both QM and ARTIQ paths. The registry's
`tof_tweezer` mapping remains unchanged; the added optical-pumping entry is not
selected by the shell.

The new QM experiment defaults `MIN_LOADED_ATOMS` to the target's site count.
With the 210-site target, a shot starting with fewer than 210 classified atoms
still takes images but skips sorting. Workflow success therefore does not prove
that atoms moved or that the target filled. The shell preserves this behavior.
Hardware protocol revision 9 in the updated device database and actual QUA
compilation, timing, camera operation and classifier compatibility require lab
validation. The permanent offline reference tests simulate those boundaries.

## Allowed source edits

The compatibility gate parses the six checked Python files without importing or
executing them. It compares normalized syntax against static, reviewed structure
fingerprints in `quarc_shell/_source_fingerprints.py`. Reference files need not
exist on the lab PC. The gate never learns or accepts new instructions merely
because it sees them in a checkout.

Allowed edits are comments, formatting/whitespace that preserve the parsed code,
and changes to the right-hand side of assignments the shell actually replaces:
`CALIBRATE`, `CQT_NAA_ROOT` and `CALIBRATION_BUNDLE_DIR` in the sequence file,
and `CQT_NAA_ROOT` in its experiment implementation. Each required assignment
must still occur exactly once at module level. Execution-call counts and the
calibration acceptance prompt are checked before structure comparison. Changed
instructions, call ordering, algorithms, docstrings, logging strings, function
signatures, missing controls or mixed reviewed snapshots still require review.
Configuration files remain subject to their existing data checks.

This changes compatibility checks, not experimental behavior. `CALIBRATE` is
still supplied by the requested mode, and replacement paths come from settings
and the run-specific destination. No source file is rewritten on disk. Reports
retain the exact observed SHA256 for every checked file even when accepted
comments/defaults make it differ from a reference byte digest. Error messages
distinguish required settings/calls from changed experiment instructions.

See [the lab retest instructions](quarc_shell_lab_retest.md) for updating the
three checkouts, running the two operations and locating new diagnostics.

## Results and diagnostics

The command prints a compact final status and log location. Detailed output,
including Python errors and native/subprocess stdout/stderr, goes to:

```text
<platform_checkout>/lab_reports/<run_id>/execution.log
<platform_checkout>/lab_reports/<run_id>/report.json
```

The same run has a full local record under
`<qm_checkout>/observe-work/data_local/shell_runs/<run_id>/`, including the request,
configuration snapshots, result manifest, and a log copy. Early setup errors may
only have the portable record because the QM output directory was unavailable.
If even the portable directory cannot be written, the command reports that on
stderr and exits nonzero. Run IDs cannot be reused.

Experiment images/arrays are associated with a unique experiment folder under
the existing `observe-work/data_local/<date>/` hierarchy, not selected by looking
for the newest run. Required occupation arrays are checked for shape, shot count,
and binary values. Missing optional image exports are reported separately.

Exit status is 0 for a completed valid workflow, 1 for a recorded failure, 130
for a recorded interruption, and 2 when the CLI or initial/final diagnostic
record cannot be established. A successful workflow does not imply perfect
physical filling of the target.

Lab operators explicitly commit/push `execution.log` and `report.json` for a run.
No Git operations happen automatically. Large scientific outputs, bundles,
installation settings, and full configuration snapshots stay on the lab PC.
The local `.runner.claim` and `request.raw.json` are diagnostic bookkeeping and
are excluded from portable Git reports by the directory's ignore rules.

## Calibration and file changes

For calibration, select `mode="calibration"` and choose `accept_calibration`
explicitly. A complete set of genuine camera frames is required by this initial
bridge. The existing training routine is used and its configured image limit
and available validation metrics are recorded. Mock occupation streams are not
reported as physical rearrangement measurements.

Each calibration writes to a new directory below
`<resolved-classical>/data/shell_calibrations/<run_id>/`. Acceptance false leaves
the previous bundle selection and contents intact. Acceptance true selects the
new bundle only after it was saved and verified. No terminal acceptance question
is needed, and calibration does not automatically start a subsequent sort.

The runner has separate Python memory but still writes the actual files it opens.
Snapshots preserve the original settings for inspection; they do not redirect
the experiment to private configuration copies or undo every write on exit.
The existing workflow can update frame dimensions in its data JSON, the selected
bundle path on acceptance, and measured latency CSV values. Those writes remain
in place and appear in the report.

The requested shot count is different: it is a temporary change to the shared
ARTIQ YAML before either ARTIQ or OPX consumes it. On normal/error cleanup the
original bytes are restored if the file still matches the shell's temporary
version. An outside edit is never overwritten. The ARTIQ dataset database keeps
the pushed values; the next normal scheduler submission pushes its YAML again.

## Interruption and recovery

Use Ctrl-C or SIGTERM for graceful interruption. The runner attempts to stop its
known Quarc job and request termination of its own ARTIQ RID. It never flushes
unrelated jobs. If hardware completion or cleanup cannot be established, the
result states that uncertainty and retains a recovery journal.

The runner locks both selected checkouts while operating. A journal at
`<qm_checkout>/.quarc_shell_recovery.json` survives forced termination or power
loss. A subsequent run refuses to continue while that journal exists. Do not
delete it just to get past the check.

Recovery is an operator action: first confirm that the previous QM/ARTIQ jobs
are no longer active. Inspect the journal's run ID, YAML path, original bytes
(base64 encoded), and original/temporary hashes. Restore the recorded original
YAML only when its current hash equals the recorded temporary hash, or establish
that it already equals the original hash. An adapter-generated
`runner_exit_unknown` marker may have no original bytes because the worker died
before returning a record; inspect available run snapshots and reconcile the
actual state rather than guessing a restoration value. If it matches neither, reconcile the
outside edit manually. Record the recovery in the previous run's report before
archiving the journal outside its active location. Do not roll back accepted
calibration/metadata updates as if they were temporary shot settings.

An unreturned deployment or submission response is treated as unknown hardware
state. A Python process ending is not evidence that instruments stopped. The
adapter provides forced local-process termination after its 30-second cleanup
grace period. It records unknown hardware state and preserves or creates a
recovery marker if a final runner record cannot be trusted.

## Offline validation

With NumPy and PyYAML available in the development environment:

```bash
python -m unittest discover -s _tests -p 'test_quarc_shell_runner.py' -v
```

The tests check contract validation, source adaptation/refusal, configuration
restoration and conflicts, logs/reports, both calibration acceptance choices,
partial outputs, swallowed ARTIQ errors, and timeout/interruption handling using
synthetic jobs. An optional check compiles the actual supported sibling source
files without importing hardware dependencies. This is not QUA compilation or
lab validation. Installed Quarc/Observe compatibility, bundle APIs, camera/ARTIQ
operation, cancellation APIs, and physical transport still require a lab run.

## Current target geometry (25 November 2026)

The current target is a filled 21-row × 10-column rectangle (210 sites) at
AOD rows 0–20 and columns 5–14, within the existing 21×21 grid. The original
centered 7×7 target remains supported for compatibility. The shell reads the
active `atom_target_location` from the existing lab configuration; it does not
rewrite the target or select any saved alternate patterns. Both runner and
adapter accept and report the actual supported target in either mode.

The classifier grid, matching bundle requirement and measured occupation-array
shape remain 21×21 (441 sites); the target describes desired occupied sites,
not the number of sites to classify. Existing camera and bundle checks still
apply. A malformed, shifted or unsupported target is rejected before deployment.
