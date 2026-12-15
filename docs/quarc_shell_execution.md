# Quarc shell execution specification

Date: 24 November 2026. Status: **step 2 specification, ready for review**. This document specifies implementation behavior; it does not provide an executable runner. The [request and result contract](quarc_shell_contract.md) remains the caller-facing interface.

## 1. Execution boundary

The adapter starts one local Python process running this repository's runner. The runner executes the existing QM host launcher and its original experiment implementations. No shell component is installed inside the QM or lab source repositories, and no existing Python source file is rewritten on disk.

The source currently exposes hardcoded settings instead of a callable host function with arguments. The initial bridge will therefore apply a short, explicitly enumerated set of changes **to Python syntax trees in runner memory**, then execute the resulting code with its original file path and module identity. A syntax tree is Python's structured representation of source code: this lets the runner replace a particular setting or call without searching and replacing arbitrary text.

This is an adaptation of the launcher at execution time, not byte-for-byte execution of its defaults. The QUA sorting methods, trigger sequencing, camera processing, classifier training, and ARTIQ kernel remain unchanged. This compatibility bridge is specific to the inspected source layout. It must refuse unsupported source changes before configuration mutation or hardware execution. A future upstream callable entrypoint can replace the bridge without changing the request contract.

## 2. Inputs from the installation

Installation settings are separate from the scientific request. An operator supplies a local JSON settings file to the example caller/adapter. The adapter passes its absolute path to the runner. This file remains local and is not an experiment request or a source file to commit with installation-specific values.

| Setting | Required behavior |
| --- | --- |
| `python_executable` | Absolute path to the Python executable already used for the QM workflow. The adapter launches this executable directly, without activating a shell or guessing an environment. |
| `qm_checkout` | Absolute path to the `customer-cqt-wilkowski` checkout. |
| `lab_checkout` | Absolute path to the lab-control checkout, irrespective of its local directory name. |
| `run_timeout_seconds` | Optional positive total execution limit. Omitted/null retains existing experiment timeout behavior; there is no invented default hardware deadline. Cancellation is still supported. |

The platform checkout is derived from the installed runner's own location. Version 1 runs from a checkout, rather than assuming an arbitrary wheel installation has a writable `lab_reports/` directory. Installation settings and experimental settings must not be mixed in the request schema.

The runner sets its working directory to `<qm_checkout>/observe-work`, places that directory on its process-local Python import path, sets `CURRENT_ENV=CQT` before configuration imports, and selects a non-interactive Matplotlib backend before importing plotting modules. This avoids blocking on the calibration helper's `plt.show()` while preserving plots saved by that helper. Log the previous environment selection and the effective selection.

The existing Quarc target names `opx` and `opc` and existing OPNIC/gRPC transports are retained. The shell adds no network service or remote execution API. Existing instrument/framework connections are still used by the QM workflow.

## 3. Paths established from the code

All relative paths below are resolved from the selected checkout, not from the caller's current working directory.

| Purpose | Path |
| --- | --- |
| Host launcher | `<qm_checkout>/observe-work/final_tof_sequence.py` |
| QUA implementation | `<qm_checkout>/observe-work/app/impl/tof_experiment.py` |
| Geometry and bundle selection | `<qm_checkout>/observe-work/configuration/DATA_CONFIG_CQT.json` |
| Camera configuration | `<qm_checkout>/observe-work/configuration/TELEDYNE_CONFIG_CQT_21x21.json` |
| Hardware configuration | `<qm_checkout>/observe-work/configuration/OPX_CQT.py` |
| Amplitude/latency files | `<qm_checkout>/observe-work/configuration/{x,y}_amplitude_calibration_coefs.csv` |
| Shared shot/image settings | `<lab_checkout>/experiments/tof_tweezer/tof_tweezer_sequence.yaml` |
| ARTIQ runner | `<lab_checkout>/experiments/tof_tweezer/tof_tweezer_run.py` |
| ARTIQ kernel source | `<lab_checkout>/controller/ARTIQ/repository/scripts/tof_tweezer_sequence.py` |
| ARTIQ submission configuration | `<lab_checkout>/experiments/runners/launcher_config.yaml` and `experiments.yaml` |
| Generated Quarc code/logs | `<qm_checkout>/observe-work/.quarc/build/` |
| Shell run record | `<qm_checkout>/observe-work/data_local/shell_runs/<run_id>/` |
| Git-transferable diagnostics | `<platform_checkout>/lab_reports/<run_id>/` |

Resolve `classical` and `tools` from the selected QM working folder. Follow and record their actual symlink destinations; do not rewrite them or assume another user's home directory. A missing destination is a setup error. Do not run `init.sh` automatically: it deletes/replaces symlink entries and is an existing installation procedure, not a per-run operation.

Read the active bundle path from the geometry JSON. Relative paths are resolved against `observe-work`; absolute paths are used as given. Rearrangement requires the bundle manifest, site map, and files successfully loaded by the installed `CalibrationBundle` implementation. Verify 441 calibrated sites and the configured image geometry using available bundle metadata. Report classifier-quality metrics, but do not introduce a new fidelity threshold. Calibration requires a writable destination and usable camera/runtime configuration, not an existing trained bundle.

The active hardware configuration reads tone amplitudes from `app/impl/aod_move_experiment.py` as text. Its presence and digest must therefore be recorded even though this is not the experiment being executed. No shell override of those amplitudes is introduced.

## 4. Compatibility checks before execution

The initial supported source references are QM `cqt-dev` at `03801c2` and lab `atom-transport` at `308a532`. Branch names are provenance, not a sufficient compatibility check. The implementation must recognize supported source digests and assert the expected syntax structure for every adapted setting/call. Changed geometry/calibration files are validated as data; they do not require pretending the source code is unchanged.

Source analysis on the initial reference produced these SHA-256 digests:

```text
QM observe-work/final_tof_sequence.py
b4c2f939e9a98bdaf67fa9cd857688d81a7900d558ee5a62f0e64ac3c3b3f1e6
QM observe-work/app/impl/tof_experiment.py
9cfeca0d3b9833cf5171cde49091a7385ed77eef68802a7c18d8a9ea6d9dd08a
QM observe-work/shared.py
1d1414cb1f6d575186cc5469beda44a06b13acfd5d70673b5d7c4bef0ae55341
Lab experiments/tof_tweezer/tof_tweezer_run.py
f3eadc70ffb116357e1c32b014bb842ef897c27cb90ef33e36ebf964357a755a
Lab experiments/runners/scheduler.py
f951a253b466a86ceb1620a68a4b18f4319e927c675b9b9c9d42b4196b953bdc
Lab experiments/runners/artiq_submit.py
082e55b1b111c3ac54a6e84e17c04c25c2581a13e390c382291bcca6cdbda437
```

The original implementation rejected any byte change to these six files. As of
15 December, compare their normalized Python instructions with reviewed source
profiles instead: ignore comments/formatting and only assignment defaults that
the shell replaces before execution. Keep assignment/call structure checks and
reject other instruction changes or mixed profiles. Exact observed SHA256
values remain in reports. See the runner guide for the permitted assignments.
Record hashes of other imported experiment/configuration sources and repository
modifications as provenance. Changes to them can affect hardware behavior even
if the bridge remains compatible. These checks do not establish reproducibility
of the entire environment from six source files.

Import/check required host dependencies using the selected Python executable. Record installed distribution versions rather than inferring them from `pyproject.toml`: that file currently declares a Quarc version constraint alongside a local wheel source with a different version string. Missing imports are setup errors; compatibility of the installed packages with generated Quarc code is ultimately checked during build/deployment. Camera drivers loaded inside Observe may not be fully checkable with host imports and must not be reported as verified merely because paths exist.

Validate data before deployment: 21×21 grid, 21 row and column frequencies, filled 21×10 target at AOD rows 0–20 and columns 5–14 (or the legacy centered 7×7 target), matching camera/bundle geometry where applicable, positive requested shots, `wait_for_opx=true`, and a valid increasing `tof_list` containing at least two images. Check that the configured exposure agrees between camera settings and ARTIQ imaging settings. Both modes use the existing QUA shot structure, which requires at least one sorting-round interval even when sorting is disabled. Retain all existing ARTIQ/QUA validation. Reject these setup mismatches rather than silently rewriting scientific settings beyond the requested shot count.

## 5. Scoped in-memory changes

### Launcher settings

Parse the existing host launcher and replace only these top-level assignment values:

| Assignment | Effective value |
| --- | --- |
| `CQT_NAA_ROOT` | Selected `lab_checkout`. |
| `CALIBRATE` | Whether request mode is `calibration`. |
| `CALIBRATION_BUNDLE_DIR` | Unique new calibration destination described in section 7. |

Require one expected assignment for each name. Keep `SAVE_FRAMES=True`, the original `__file__`, and the original launcher location as the basis of existing imports. Do not use `runpy` initial globals alone to supply these values: the launcher's own assignments would overwrite them.

For `app.impl.tof_experiment` only, install a narrowly scoped import loader that replaces its top-level `CQT_NAA_ROOT` assignment with the selected lab path before class construction. Preserve the original module name, package, and `__file__`. Let the launcher's existing `quarc.build` complete before it imports the implementation and generated classes. Do not replace QUA methods or generated code.

### Calls observed or adapted by the bridge

Replace only the enumerated call sites below with shell-owned delegates. Each delegate calls the original function except where a return value explicitly supplies the requested choice. Record these adaptations in the report.

| Call site | Delegate responsibility |
| --- | --- |
| `quarc.run(...)` in the launcher | Before deployment, verify `TofExperiment.num_shots`, grid, target, frame count, and `DO_SORT` agree with the request; call original `quarc.run` and retain its returned job for cleanup. |
| `runner_module.run()` inside `_start_artiq_sequence` | Call the existing lab runner with its supported `scheduler=` injection and explicit YAML path; capture submission outcome as described below. |
| `capture_frames_async(...)` in the launcher | Call the existing helper. Preserve genuine/missing-frame information before the launcher substitutes blank images. In calibration mode require complete frame capture using the helper's existing `allow_missing=False` option. |
| `default_output_dir(__file__)` in the launcher | Return the invocation's already-created experiment output folder. |
| `calibrate_atom_classifier(...)` in the launcher | Call the existing helper, retain its returned bundle/metrics, verify the saved bundle can be loaded, and record the capture/sample counts. |
| The specific `input("Accept calibration bundle? (y/n) ")` call | Return `y` or `n` from `accept_calibration`; reject unexpected input prompts rather than reading an unattended terminal. |

Bind the frame-capture wrapper before the launcher's `from shared import ...` binds that helper, or adapt that exact call through the syntax tree. Record missing indices when the capture future is read, before any `None` values are replaced with zeros. Do not silently replace the helper's entire capture implementation. The complete-capture rule in calibration prevents training on fabricated blank replacement frames. Rearrangement may still return successful measured occupation with warnings for missing optional full-image exports.

The host launcher exits with `SystemExit(0)` after calibration. Treat that as an expected control path only if a bundle was actually produced and the acceptance outcome verified. Any other exception/exit, missing required output, or failed cleanup remains a failure.

This bridge must not globally rewrite `input`, arbitrary imports, or arbitrary path strings. The implementation requires offline checks proving exact adaptation counts, untouched source bytes on disk, and the absence of deployment for incompatible source.

### ARTIQ submission observation

The lab runner already accepts a `scheduler` argument, but catches exceptions and returns `None`. Supply a wrapper around the real `ARTIQScheduler` that records its call, effective YAML shot count, returned RID, and any exception. Invoke the existing runner's `run(yaml_path=shared_yaml, scheduler=observed_scheduler)`.

After it returns, require that submission was attempted exactly once with the expected experiment/YAML/count and that no exception was recorded. Re-raise recorded errors at the shell boundary even if the existing runner printed and swallowed them. This preserves existing lab source while preventing false shell success. Record the RID as soon as the underlying submission helper provides it; if that requires wrapping its submit function, delegate unchanged arguments and return value.

The existing scheduler considers removal from the ARTIQ schedule to be completion, including some error cases. Do not interpret schedule removal alone as proof of successful hardware execution. Require the QM job/output evidence too. If the running ARTIQ master cannot establish that its repository matches the selected lab checkout, state that limitation in the report; do not fabricate verification. Lab deployment instructions must tell operators to start the master against that checkout's `controller/ARTIQ` repository as required by the existing setup.

## 6. Shared shot count and configuration records

Acquire one operating-system file lock associated with the selected QM checkout before modifying shared inputs. Also record the selected lab checkout. The initial supported installation is one QM/lab pair; independent shell installations must not share the same lab configuration concurrently. The lock coordinates this shell only. Operators must avoid running standalone experiments or editing shared settings during a shell run.

Create a recovery journal before temporary changes. Save original file bytes/hashes, requested count, lab path, and run ID. Snapshot the data JSON, camera JSON, shared ARTIQ YAML, latency CSVs, hardware configuration and its amplitude source, ARTIQ registry/launcher settings, and relevant experiment source digests. Save the current bundle manifest and a content-hash inventory of its files when used; do not copy the full bundle into Git reports.

Change only the `scan.num_shots` scalar in the shared YAML. Preserve unrelated content and comments; require one unambiguous scalar, write atomically, and parse/read back the result. Do not reserialize the whole YAML document just to change one count. Apply before importing the QUA implementation or invoking the lab runner. Check it again immediately before both OPX deployment and ARTIQ submission. Retain the requested value until the run and its consumers have completed.

Restore the original YAML bytes during cleanup only if the current file still matches the shell's temporary version. If another process edited it, do not overwrite that edit: mark cleanup incomplete and retain the journal. In normal execution this returns the YAML to its original state while leaving legitimate JSON/CSV updates intact.

The ARTIQ parameter push writes persistent dataset values, including the requested count. Restoring the YAML does not restore the master's dataset database. Record that fact; the next submission through the existing scheduler pushes its YAML again. Do not issue an unrequested second hardware submission or bulk-reset other ARTIQ datasets during cleanup.

## 7. Calibration destinations and acceptance

Resolve the writable calibration root from the working folder's `classical` link. Each calibration writes to a fresh path:

```text
<resolved-classical>/data/shell_calibrations/<run_id>/
```

Require that the destination does not exist. Do not reuse the currently selected bundle path. This matters even when acceptance is false: training into the old directory would overwrite its contents while leaving its path unchanged.

Before training, record the active bundle path. Train with the existing helper and save/load the produced bundle. Verify the resulting site count and grid metadata before allowing acceptance. Return its available validation metrics without inventing a new quality policy.

- Acceptance `false`: answer the launcher's existing prompt with `n`; verify the active selection did not change. Keep the new bundle as an output for inspection.
- Acceptance `true`: answer `y` only after bundle verification succeeds; let the launcher save the new path through its existing `DataConfig.save`; reload the JSON and verify that the selected path resolves to the produced bundle.

If generation or selection fails, report failure and preserve available diagnostic outputs. Do not label a request as accepted just because it asked for acceptance. Previously selected bundle contents remain untouched. For an interrupted selection, record the actual on-disk selection if readable; otherwise record it as unknown and require recovery review.

## 8. Experiment output association and collection

Create the experiment folder before deployment, with a unique invocation suffix:

```text
<qm_checkout>/observe-work/data_local/<YYYYMMDD>/
  <HHMMSS>_final_tof_sequence_<run_id>/
```

Record its absolute path and supply it through the scoped `default_output_dir` delegate. Existing image/array/plot writers keep their original behavior and write into this folder. This keeps the established output root and date structure while preventing selection of another run's files. Never identify this invocation by searching for the latest folder.

For rearrangement, load the saved initial/final occupation arrays and require shape `(shots, 21, 21)`, binary contents, and matching requested count. Validate all-image data against the YAML image count when present. Occupation maps are in camera/classifier coordinates; the target is in AOD coordinates, with the existing transformation AOD `(r,c)` → classifier `(c,20-r)` for this square grid. Record that convention. Report target filling only when computed from measured final maps, not from simulated/planned moves.

For calibration, require complete genuine-frame capture for this initial bridge, the expected `shots × len(tof_list)` captures, and a saved/loadable 441-site bundle. Record how many frames were captured and how many the existing calibration helper actually used; it defaults to loading at most 200 images. This stricter bridge rule is permitted by the step 1 contract and avoids accepting a classifier trained on placeholders. Derive completed shots from complete capture evidence, not mock occupation streams.

Retain available frame-missing indices in the portable report, including any replacement blanks produced by existing plotting/export code. Optional plots and timing outputs may generate warnings. Required occupation/bundle failures, shell acceptance mismatch, or failed temporary cleanup prevent `succeeded` status.

The existing launcher's internal fetches can open a Quantum Machines manager to retrieve an existing job's results. The shell does not open or replace the platform's earlier direct-control connection or submit its own sorting program alongside Quarc.

## 9. Lifecycle, logs, cancellation, and recovery

1. The adapter reserves `lab_reports/<run_id>/`, writes an initial diagnostic report, and opens the log before starting the selected Python executable. Launch failures therefore have a record even if the runner cannot import anything.
2. The runner validates the request/settings/source, reserves the shell run directory, acquires the experiment lock, checks for unresolved recovery journals, and establishes its log copy. Fail without hardware/configuration changes when checks fail.
3. Snapshot inputs, create the recovery journal, apply the temporary shot setting, and execute the adapted launcher in the runner process. The original Quarc build/deploy → start frame capture → start ARTIQ runner → wait/result processing sequence is retained.
4. Capture stdout/stderr, job/RID evidence, genuine-frame metadata, actual settings, package versions, source hashes, and changed files. Keep a reference to any Quarc job returned even if a later launcher step fails.
5. Stop remaining known jobs when necessary, settle execution before restoring shared settings, validate/collect outputs, perform cleanup, and write `result.json` and portable `report.json`. Write JSON atomically to avoid treating a truncated report as final.
6. Release the lock after finalization. Preserve incomplete recovery journals. No automatic Git commits, pushes, or experiment retries.

Use explicit runner arguments such as `--request <absolute-file>` and `--settings <absolute-file>` with an argument list, not a shell command string. The adapter uses unbuffered Python execution and captures both output streams from process start. It retains a portable log even if the runner crashes. On normal completion, the two log locations must contain the same execution record; report any copying/finalization failure.

On cancellation or a configured timeout, first request graceful runner cleanup. A runner signal handler raises an interruption in its main thread so `finally` blocks can execute. Attempt `job.stop()` for the known Quarc job and cancel only this invocation's known ARTIQ RID using the installed scheduler's supported API. Do not flush unrelated ARTIQ jobs or assume a stable abort method without checking the installed API. Capture inability to abort as unknown/incomplete state.

The adapter may force-terminate its local runner process group after a documented cleanup grace period (initially 30 seconds). A forced process termination does not prove the OPX or ARTIQ stopped. The adapter records interruption, known output paths, and cleanup `unknown`/`incomplete`. It must not claim restoration or hardware safety that it could not observe.

For SIGKILL, power loss, or failed cleanup, the journal remains. The next shell invocation detects it and refuses a new hardware run. Operators must confirm that the previous QM/ARTIQ execution is no longer active, restore only the recorded temporary YAML change if its expected hash still matches, and record recovery before a new run. Do not automatically restore shared inputs while instruments may still be consuming them. Normal accepted bundle/metadata/latency updates are not rolled back as temporary settings.

If a run fails after deployment but the shell cannot establish that its hardware jobs have stopped, retain the recovery requirement and avoid restoring settings for reuse. Reports distinguish software exit, cleanup, and known/unknown hardware state. Running another experiment is never an automatic consequence of a timeout.

## 10. Reports and configuration persistence

Follow the step 1 manifest schema. In `report.json`, add operational detail within the existing `configuration`, `environment`, and `file_changes` sections: resolved link paths, effective mode/shots, source adaptations and hashes, selected/produced bundle identity, capture completeness, output directory, job/RID evidence, and recovery-journal location/state. Unknown values remain explicit.

Persistent writes by existing code remain permitted: JSON frame dimensions, accepted bundle selection, measured latency CSV values, generated Quarc build files, and ARTIQ datasets. A new process shares these actual files/services; its exit does not undo writes. `inputs/` contains starting file copies for inspection, not a private configuration redirected into the experiment. Only the temporary requested YAML count is restored automatically, subject to the conflict checks above.

Keep logs and compact reports eligible for Git tracking in `lab_reports/`. Large images, arrays, trained bundles, complete input snapshots, and installation settings stay on the lab PC. Paths in a pushed report do not transfer referenced data. Operators commit/push reports deliberately; developers pull and inspect them on development machines.

## 11. Implementation checks and remaining lab validation

Offline checks for later implementation must cover exact source adaptation, unsupported-source refusal, both mode choices, no source-file modifications, changed installation paths, shared shot count/order, conflict handling, YAML restoration, calibration destination isolation, swallowed ARTIQ errors, expected calibration `SystemExit`, missing-frame detection, run-specific output attribution, early logging failures, timeouts/interruption, and report generation. These tests use synthetic dependencies and outputs, not real deployment.

Later lab execution checks the selected Python environment, Quarc-generated compatibility, target configuration, Observe drivers and bundle loading, ARTIQ master repository, trigger synchronization, actual rearrangement/calibration results, and cancellation behavior. Operators return logs/reports through GitHub. Access to the lab PC is not required to implement this specification; it is required to validate actual instrument operation.

Source-dependent behavior is now specified against the inspected revisions. Compatibility with the lab's installed packages and termination APIs remains explicitly subject to that later validation. No package code, wrapper implementation, or hardware execution is delivered by step 2.
