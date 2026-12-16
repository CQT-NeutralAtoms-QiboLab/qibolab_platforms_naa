# Quarc shell validation and lab acceptance

## December 15 update

The permanent shell test suite now contains 88 passing tests, including the
reviewed QM `a4aa152` and lab `f50126e` snapshot on their respective `cqt-dev`
branches. Tests cover rearrangement, calibration acceptance/rejection, failed
ARTIQ submission, refusal of mixed or changed sources, the current 210-site
target and two-image-per-shot settings. Source fixtures are under
`_tests/fixtures/quarc_shell/20261215/` with their provenance and limitations.
These results use simulated instruments/training and do not establish actual
QUA compilation, classifier compatibility or hardware execution. Earlier
validation details below describe the original November baseline.

Source-edit tests accept comments, formatting and replaced defaults while
retaining exact observed hashes. They reject missing controls, extra deployment
calls, changed instructions/algorithms and mixed snapshots. A current-source
workflow test executes each operation with accepted formatting/default changes
and confirms that the requested mode wins over the file's default.
All 11 reviewed structure fingerprints were also verified with Python 3.13.11,
3.14.8 and 3.15.0. These cross-version checks parse source only.

Validation date: 24 November 2026. Branch: `eo-quarc_shell`.

**Offline validation is complete for the checks described here. Lab acceptance
is pending.** No real camera, ARTIQ service, Quarc deployment, or atom transport
was used. No dependencies were installed and no Git changes were pushed.

## 1. Offline checks and their limits

| Check | Evidence | What it establishes |
| --- | --- | --- |
| Combined shell suite | 53 unittest methods, including reference-source and additional failure-path checks. | Request/result handling, file changes, process control, and the tested host workflow behavior. |
| Adapter on Python 3.14 | 13 unittest methods using the standard library and synthetic child processes. | Caller/process/manifest handling on the major Python version requested by the inspected QM project. |
| Adapter on Python 3.15 | Same 13 unittest methods. | Caller isolation from NumPy and hardware dependencies in another available interpreter. |
| Actual source integration | Four tests execute copies of the pinned host launcher, QUA implementation class definitions, and lab runner/scheduler/submission code. | Correct mode/path substitution, deployment-before-submission order, consistent shot count, both acceptance choices, and observation of a submission error swallowed by the lab runner. |
| Source preservation | Supported source digests checked before/after reference tests. | Existing QM/lab source files remain unchanged. |
| Occupation formats | Numeric NPY files written by NumPy in versions 1, 2, and 3, with tested endian/type variants. | Caller-side format/shape/binary-value checks without importing NumPy into the caller. |
| Recovery and reporting | Journal ownership/conflicts, interruption during cleanup, log-copy failures, malformed reports, timeout, forced termination, and startup failures. | These cases cannot silently become successful results or erase another run's recovery record. |
| Broader platform suite | Legacy tests also run; existing failure documented below. | The entire platform repository must not be described as passing. |

The combined suite runs under the existing Python 3.13 development environment
with NumPy/PyYAML and plotting dependencies. Cross-version adapter checks do not
establish that Linux camera drivers or compiled Quarc/Observe wheels work on the
development machine or on the lab PC.

Observed interpreters were Python 3.13.11 for the combined suite, 3.14.8 for the
adapter-only suite, and 3.15.0 for the adapter-only suite. All 53 combined methods
ran without skips in this workspace. An instrumented run with coverage.py's
branch option reported 91% total coverage for `quarc_shell`; this measures the
instrumented test process, not real hardware or every separate subprocess.

### What is substituted in reference-source tests

The reference integration tests copy supported source/settings into temporary
checkouts. The actual launcher and ARTIQ host-submission code execute, including
their normal import and file-handling paths. The loader executes the actual QUA
implementation's Python class definitions with the configured lab root.

Quarc build/deploy, generated base classes, QUA primitives, Observe, camera/frame
capture, classifier training, and ARTIQ RPC endpoints are synthetic test objects.
The QUA experiment body and ARTIQ kernel do not run. Network socket connections
are blocked during these tests. Frame and occupation data are synthetic and make
no claim about physical filling or classifier quality.

These tests are stronger than syntax-only inspection, but they do not validate
real Quarc lowering, generated-code compatibility, bundle APIs, instrument
connections, camera latency, or trigger timing. The reference tests require the
supported sibling checkouts; their absence is an explicit skip rather than a
claim that the original source was exercised.

### Validation fixes

The additional review found and corrected three cases:

1. **Recovery journal ownership:** creating the initial journal is exclusive.
   A transaction cannot overwrite, restore, or remove a journal owned by another
   run. Ownership is checked again before YAML restoration.
2. **Interruption during cleanup:** a pending configuration transaction is
   reported as unknown until restoration completes. An interruption during
   cleanup preserves that state and the journal instead of reporting that no
   cleanup was needed.
3. **Local log-copy failure:** the portable report and, where writable, local
   result are updated to record failure. The result points to the available
   portable log rather than leaving a contradictory local success result.

These changes have focused offline regression checks. They do not introduce new
scientific controls or modify existing QM/lab source.

## 2. Known failure in the older direct-control platform

The broader test suite encounters `NameError: name 'N_COLUMNS' is not defined`
in [`naa/platform.py`](../naa/platform.py). That file matches the committed branch
baseline. The same failure was reproduced from an untouched `git archive HEAD`
extracted into a temporary checkout and tested in a fresh subprocess.

This affects the earlier direct-control platform's loading and dependent
fixtures. It is not caused by loading the separate `quarc_shell` package. The
operation shell does not call `create_platform("naa")` or import that platform
to launch Quarc. The old platform was not changed as part of this validation.

The final broader-suite result was **60 passed, 1 failed, 28 setup errors**
(plus 39 passing subtests). The failure and setup errors share the existing
undefined-constant cause. Its failures must remain visible; passing shell checks
are not a replacement for a passing legacy platform suite.

## 3. Reproduce offline checks

From the platform checkout, use the available development environment for all
shell tests:

```bash
python -m unittest discover -s _tests -p 'test_quarc_shell_*.py' -v
```

For the adapter-only tests, no NumPy or QM dependencies are required:

```bash
python3.14 -m unittest discover -s _tests -p test_quarc_shell_adapter.py -v
```

For the whole platform suite, including the known baseline failure:

```bash
QIBOLAB_PLATFORMS="$PWD" python -m pytest _tests -q
```

The shell tests use temporary installations, not the actual lab filesystem.
Reference-source tests compare source digests before loading the supported files.
Do not change pins merely to make a changed source revision pass: review the
bridge against the revision first.

## 4. Remaining lab acceptance

This section is a procedure for later execution on the lab PC. It was not run
as part of offline validation. There is no remote-access prerequisite: the code
and later reports are transferred through GitHub by the operators/developers.

### Preparation without launching instruments

1. Ensure the reviewed shell branch has been published, then pull it onto the
   lab PC. Record the shell, QM, and lab branch/commit identities. The supported
   QM/lab references are `03801c2` and `308a532` with the current bridge's source
   digests; compatible data settings may have changed independently.
2. Prepare a local installation settings JSON using the
   [adapter guide](quarc_shell_adapter.md). Select the existing working QM Python
   environment; do not rebuild it blindly from the repository's wheel declarations.
3. Run the example with `--help`. Confirm the selected worker Python executable
   and installed package versions. Reading package metadata is not proof of
   camera-driver compatibility; deployment will check that later.
4. From the platform checkout, check the source layout without executing the
   experiment. Replace the example settings path:

   ```bash
   /srv/neutral-atoms/qm-env/bin/python - <<'PY'
   from quarc_shell._files import read_json
   from quarc_shell._bridge import check_sources
   from quarc_shell.contracts import Settings

   settings = Settings.parse(read_json("/srv/neutral-atoms/settings/lab.json"))
   for path, fingerprint in check_sources(settings.qm_checkout, settings.lab_checkout).items():
       print(path, fingerprint)
   PY
   ```

5. Confirm that the existing Observe `classical`/`tools` links resolve on that
   installation, that the active 21×21 camera/geometry settings match, and that
   rearrangement's selected bundle is present. Calibration does not require an
   old trained bundle. A missing dependency/path must be resolved from the run
   log, not bypassed by changing the shell's success checks.
6. Start the existing ARTIQ master against the selected lab checkout's controller
   repository using the established lab procedure. Confirm existing Quarc
   `opx`/`opc` targets and instrument connections. Keep unrelated experiments
   out of the queue while validating the shared workflow.

### Controlled experiment cases

Use the [documented example commands](quarc_shell_adapter.md). Each invocation
generates a distinct run ID and writes its request/log/report before launching
the worker. Choose shot counts using established lab calibration practice; the
example calibration count of 100 is not a new classifier-quality threshold.

| Case | Requested controls | Evidence to inspect |
| --- | --- | --- |
| Rearrangement using the current bundle | `--mode rearrangement --shots 2`, or another operator-selected count. | Correct mode and equal ARTIQ/OPX shots; measured initial/final `(shots,21,21)` arrays; source/parameter provenance; restored YAML; actual target filling assessed separately from software completion. |
| Calibration without selection | `--mode calibration --shots 100 --reject-calibration`. | Genuine frames, saved/loadable new 441-site bundle, available metrics, previous bundle path and contents unchanged, sorting disabled. |
| Calibration with selection | `--mode calibration --shots 100 --accept-calibration`, after reviewing the calibration workflow. | New unique destination; active selection points to the new verified bundle; original bundle contents preserved; no terminal acceptance prompt. |
| Rearrangement after accepted calibration | Rearrangement mode and an operator-selected shot count. | The newly selected bundle is actually loaded and results are measured occupation, not calibration's mock stream. |
| Operator-controlled cancellation | Interrupt a planned lab validation run using the established lab procedure. | Known QM job/RID cleanup, truthful ended/unknown state, journal retained when required, no unrelated queue flush, and a diagnostic report returned. |

Missing frames in calibration are a failure in this initial bridge, not permission
to train on blank replacement images. Capture timing and classifier quality must
be investigated using the actual frame logs; offline success does not resolve
those physical/runtime questions.

If a run reports unknown hardware state or an incomplete journal, complete the
[recovery procedure](quarc_shell_runner.md) before requesting another experiment.
Do not deliberately force-kill real instrument execution merely to reproduce an
offline crash test; any lab interruption test needs operator control of the
experiment and its recovery.

### Return evidence through GitHub

For each validation case, retain the complete local run record and scientific
outputs on the lab PC. Push only the compact diagnostic files in the platform
repository. Example from its root:

```bash
report_run_id=REPLACE_WITH_RUN_ID
git add -- "lab_reports/$report_run_id/execution.log" "lab_reports/$report_run_id/report.json"
git diff --cached --stat
```

Review the staged files, then commit/push the reports using the team's normal
Git process. Developers pull those reports and inspect outcome, code revisions,
effective settings, missing frames, errors, and recovery state. Paths in the
report identify lab files; they do not transfer images, arrays, or bundles.

Track acceptance without filling in results that have not been observed:

| Case | Run ID | Report reviewed | Physical/runtime conclusion |
| --- | --- | --- | --- |
| Current-bundle rearrangement | Pending | Pending | Pending |
| Calibration reject | Pending | Pending | Pending |
| Calibration accept | Pending | Pending | Pending |
| New-bundle rearrangement | Pending | Pending | Pending |
| Controlled cancellation/recovery | Pending | Pending | Pending |

Step 6 is fully complete only after the relevant lab cases and their returned
reports have been evaluated. The circuit-facing layer remains a later step.
