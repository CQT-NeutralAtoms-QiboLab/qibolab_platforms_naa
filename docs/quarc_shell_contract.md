# Quarc shell request and result contract

Date: 24 November 2026. Status: **step 1 specification**. This defines the first interface.

## 1. Purpose and boundary

The shell offers two operations through one request format: run the existing rearrangement workflow, or capture images and train its classifier. The caller selects the operation; QM's existing Quarc/Observe/ARTIQ system performs it. All execution and file exchange happen on the lab PC.

The current supported setup is a **21×21 grid with a filled 21-row × 10-column target (210 sites), covering AOD rows 0–20 and columns 5–14**. The legacy centered 7×7 target remains supported, using its matching camera configuration and classifier data. These are existing experiment settings, not caller-supplied matrices in this first contract. Rearrangement requires an existing matching trained bundle; calibration can create one without requiring a previous trained bundle.

The example caller, adapter, runner, and contract implementation will belong to this repository. This document specifies their shared data format, independently of which Python executable runs the runner. Native gates, circuit transpilation, and a circuit-facing backend are future work. It will require connecting more Qibo native operations to the adapter. 

## 2. Request

The example caller supplies `mode`, `shots`, and `accept_calibration`. The adapter generates a unique `run_id` and supplies `schema_version`. It saves the complete request as `request.json` before starting the runner.

```json
{
  "schema_version": 1,
  "run_id": "20261124T061500Z_a31f9c2e",
  "mode": "rearrangement",
  "shots": 10,
  "accept_calibration": false
}
```

| Field | Type and permitted values | Meaning |
| --- | --- | --- |
| `schema_version` | Integer, exactly `1` | Identifies this format. Unsupported versions are rejected. |
| `run_id` | String, 1–80 ASCII letters, digits, underscores, or hyphens | Correlates the request, log, results, and Git report. Generated uniquely by the adapter; an existing run directory must not be reused. |
| `mode` | `"rearrangement"` or `"calibration"` | Selects exactly one workflow. |
| `shots` | Positive integer; JSON booleans are not integers for this field | Number of experimental shots to request on both ARTIQ and OPX. Required; no silently inherited count. |
| `accept_calibration` | Boolean | Whether a newly produced classifier bundle is selected for subsequent runs. Must be `false` in rearrangement mode. Explicitly required in calibration mode as well. |

All five fields are required in the saved request. Unknown fields, missing fields, invalid values, and unsupported versions produce a request-validation error. A rejected request must not start hardware execution or change experiment settings. The example caller must make the chosen mode and shot count visible; its final command-line spelling is deferred until implementation.

A calibration request differs only in the selected values:

```json
{
  "schema_version": 1,
  "run_id": "20261124T063000Z_c24e615b",
  "mode": "calibration",
  "shots": 100,
  "accept_calibration": true
}
```

With `accept_calibration=false`, calibration still produces a bundle, but the shell does not select it as the active bundle for subsequent rearrangement. With `true`, selection happens only after bundle generation succeeds. No terminal question should be needed to decide acceptance: the request carries that choice. Ensuring this behavior with the existing launcher is a step 2 requirement.

Calibration does not automatically run rearrangement afterward. Acceptance does not certify classifier fidelity or prove successful atom rearrangement; available classifier metrics belong in the outputs.

### Settings outside this request

The first request does not expose arbitrary changes to target patterns, geometry, frequencies, camera settings, laser settings, or pulse timing. Python executable selection, QM/lab checkout locations, and working directories are installation settings, not experimental controls in `request.json`; their exact representation will be specified in step 2. The actual paths and configurations used must be recorded in the run report.

## 3. Execution guarantees visible to the caller

1. The selected mode must be applied deliberately. Launching the checked-in calibration default is not acceptable for a rearrangement request.
2. The requested shot count must reach both OPX construction and ARTIQ submission through their shared YAML setting, with that setting held stable during the run. If this cannot be established, execution must fail rather than silently use another count.
3. Relevant starting configuration files are copied into `inputs/` before caller-requested changes. Normal experiment updates are permitted and recorded.
4. Temporary changes made solely to supply this request, including the shot count, are restored during normal/error cleanup. Incomplete restoration must be reported. Recovery after abrupt process termination is a step 2 design requirement, not a guarantee of this unimplemented contract.
5. A generated bundle, a selected bundle, and successful rearrangement are separate facts in the result.
6. Execution is for one invocation at a time against shared experiment settings. The execution specification defines the checkout lock and recovery journal.
7. No automatic retry of a hardware run is implied by a failure; a retry is a separate request with a new run ID.

## 4. Result manifest

The runner writes `result.json`. The adapter reads it and makes the same information available to the caller. Large arrays and camera images are referenced by path rather than embedded in JSON.

The following is an illustrative successful rearrangement manifest. Paths and identifiers are examples, not files created by step 1.

```json
{
  "schema_version": 1,
  "run_id": "20261124T061500Z_a31f9c2e",
  "mode": "rearrangement",
  "status": "succeeded",
  "requested_shots": 10,
  "completed_shots": 10,
  "started_at": "2026-11-24T06:15:00Z",
  "finished_at": "2026-11-24T06:16:10Z",
  "run_dir": "/srv/neutral-atoms/customer-cqt-wilkowski/observe-work/data_local/shell_runs/20261124T061500Z_a31f9c2e",
  "log_path": "/srv/neutral-atoms/customer-cqt-wilkowski/observe-work/data_local/shell_runs/20261124T061500Z_a31f9c2e/execution.log",
  "geometry": {"rows": 21, "columns": 21},
  "target": {"rows": 21, "columns": 10, "sites": 210},
  "artifacts": [
    {
      "kind": "occupation_before",
      "path": "/srv/neutral-atoms/customer-cqt-wilkowski/observe-work/data_local/20261124/061500_final_tof_sequence/atom_location.npy"
    },
    {
      "kind": "occupation_after",
      "path": "/srv/neutral-atoms/customer-cqt-wilkowski/observe-work/data_local/20261124/061500_final_tof_sequence/atom_location_after_sort.npy"
    }
  ],
  "calibration": null,
  "cleanup": {"status": "completed", "message": null},
  "warnings": [],
  "errors": []
}
```

### Field definitions

| Field | Meaning |
| --- | --- |
| `schema_version`, `run_id`, `mode` | Version and identity matching the validated request. |
| `status` | `succeeded`, `failed`, or `interrupted`, with the meanings below. |
| `requested_shots` | Count from the validated request. |
| `completed_shots` | Count established from available experiment evidence; `null` if unknown. Never inferred merely from the request or a process exit code. |
| `started_at`, `finished_at` | UTC timestamps in ISO 8601 format with a `Z` suffix. Start is when this shell invocation begins, including checks. |
| `run_dir`, `log_path` | Absolute lab-PC paths to the shell run record and full log. |
| `geometry`, `target` | Actual configured grid and rectangular target dimensions/site count, not invented measurement results. Use `null` if a failure occurs before they can be read. |
| `artifacts` | List of available outputs with `kind` and absolute `path`. A directory is allowed for grouped outputs such as frames. Only list paths confirmed to exist. |
| `calibration` | Calibration outcome object in calibration mode; `null` in rearrangement mode. |
| `cleanup` | `status` is `not_needed`, `completed`, `incomplete`, or `unknown`; `message` explains a problem or is `null`. |
| `warnings` | List of readable strings for non-fatal issues, such as missing optional image exports. |
| `errors` | Ordered list of error objects. Preserve the original failure first and append cleanup/reporting errors rather than hiding it. Empty only for successful results. |

### Status meanings and output requirements

- **`succeeded`:** the requested workflow completed, its required outputs are present and readable, and temporary-setting cleanup completed or was unnecessary. This does **not** mean every target site contains an atom.
- **`failed`:** validation, checks, execution, required-output collection, or cleanup failed. Partial outputs may still be returned. Optional export failures may be warnings when required outputs remain intact.
- **`interrupted`:** execution was cancelled or interrupted. Hardware completion may be unknown. Partial outputs and cleanup state must be recorded when recoverable.

For successful rearrangement, the result must identify measured initial and final occupation arrays. Their shape/count must establish the requested number of shots on the configured grid; additional image-round maps may be returned. Classification-derived camera coordinates must be identified in the report so the target's AOD coordinates are not confused with them. A predicted final occupation is not a substitute for a measured one.

For successful calibration, the result must identify a produced bundle and whether it was selected. Calibration mode's mock-classifier occupation streams must not be presented as measured rearrangement results. `completed_shots` can be `null` if the available capture evidence does not reliably establish the count; the report must explain that uncertainty. Missing captured frames must be reported, and there must be enough usable data for the existing calibration routine to produce its bundle. We are not inventing a new classifier-quality threshold in step 1.

Images, all-round occupation arrays, plots, timing arrays, and classifier metrics are included when available. The shell does not fabricate missing values or treat blank replacement images as genuine captured frames.

Supported artifact kinds for version 1 are `occupation_before`, `occupation_after`, `occupation_all_images`, `frames`, `plots`, `timing`, and `classifier_bundle`. Further kinds require a documented contract update.

### Calibration outcome

```json
{
  "accept_requested": true,
  "produced_bundle_path": "/srv/neutral-atoms/observe/classical/data/calibration_bundle_tof_21x21_aod",
  "selected_for_future_runs": true,
  "previous_bundle_path": "/srv/neutral-atoms/observe/classical/data/previous_bundle",
  "active_bundle_path": "/srv/neutral-atoms/observe/classical/data/calibration_bundle_tof_21x21_aod"
}
```

Paths are `null` until known. `selected_for_future_runs` is `true`, `false`, or `null` if selection could not be determined. `true` requires checking the resulting active configuration; the acceptance request alone is not evidence of selection. If training succeeds but requested selection fails, the overall result is `failed`, with the produced bundle still reported.

The implementation must distinguish preserving the previous selection from overwriting bundle contents at the same path. Acceptance `false` must not silently replace the classifier used by future runs. Bundle destination/reuse handling is a required step 2 decision.

## 5. Errors and early failures

An error object has three required fields:

```json
{
  "code": "missing_dependency",
  "stage": "setup",
  "message": "The selected Python executable cannot import quarc_observe. See execution.log for the traceback."
}
```

`stage` is one of `validation`, `setup`, `execution`, `collection`, `cleanup`, or `reporting`.

| Error code | Meaning |
| --- | --- |
| `invalid_request` | Bad JSON, unsupported schema version, or invalid/missing request fields. |
| `run_conflict` | Run ID already exists or another invocation owns the shared experiment settings. |
| `missing_path` | Required checkout, configuration, bundle, or external Observe path is absent. |
| `missing_dependency` | Required Python package or runtime component cannot be loaded. |
| `configuration_error` | Mode, matching geometry/bundle, shot settings, or another required setup condition cannot be established. |
| `launch_error` | Runner or existing experiment could not be started. |
| `execution_error` | The existing workflow reported an execution failure. |
| `execution_timeout` | A configured execution deadline was exceeded. The execution specification defines the installation-level optional deadline. |
| `interrupted` | Cancellation or interruption was observed. |
| `output_error` | Required outputs are missing, unreadable, inconsistent, or cannot be associated reliably with this invocation. |
| `cleanup_error` | Temporary settings could not be restored or another required cleanup failed. |
| `report_error` | Result, log, snapshot, or portable report could not be written. |
| `internal_error` | An unexpected shell failure; diagnostic detail belongs in the log. |

The process uses exit code zero only for success, and nonzero for failure/interruption. An exit code alone is insufficient evidence of a successful experiment: the adapter also validates the manifest and expected outputs. A missing or malformed manifest is an error, even if the process returned zero.

If the runner cannot start or dies before writing a manifest, the adapter produces a failure/interruption record using available evidence; it must not claim that hardware stopped safely. Unknown facts remain `null` or `unknown`. For malformed input, the adapter's generated run identity still identifies the diagnostic record; request-derived fields that cannot be validated are `null`, and the raw request is retained for diagnosis.

Reporting starts before QM imports/checks so missing dependencies can be diagnosed. If the intended report location itself cannot be written, the caller must receive a clear error with any available log location. No file-based contract can promise a saved report when the disk is unwritable.

## 6. File locations and portable lab report

Full local records use:

```text
<qm-checkout>/observe-work/data_local/shell_runs/<run_id>/
  request.json
  execution.log
  inputs/
  result.json
```

Existing QM images/arrays remain in their experiment output folders under `observe-work/data_local/`. A result path points to the lab-local file; it does not transfer it.

For debugging through GitHub, the shell also writes:

```text
<platform-checkout>/lab_reports/<run_id>/
  execution.log
  report.json
```

`execution.log` contains shell diagnostics and existing execution stdout/stderr, including checks and failure tracebacks. It must not stop at the first error and omit subsequent cleanup problems. Keep the log readable and include the run ID and relevant paths.

`report.json` has these required top-level fields:

| Field | Contents |
| --- | --- |
| `schema_version` | `1`. |
| `request` | Copy of the saved request; `null` if invalid. |
| `result` | Same structured result as `result.json`, including partial outputs and errors. |
| `repositories` | Entries for platform, QM, and lab repos: checkout path, branch, commit, and whether there were tracked-file modifications at run start. Unknown values are `null` with a warning. |
| `environment` | Selected Python executable/version, working directory, and discovered versions of Qibo, Qibolab, Quarc, Observe, qm-qua, and sipyco. Missing/version-unavailable entries are explicit rather than guessed. |
| `configuration` | Paths to geometry JSON, camera JSON, shared ARTIQ YAML, selected classifier bundle, and snapshot directory; actual grid/target and coordinate convention. |
| `file_changes` | Entries identifying tracked configuration inputs that changed, whether the change was temporary or persistent, and whether temporary changes were restored. Snapshot paths and before/after content hashes make the record traceable; hashes do not include file contents. |

The exact nested representation for provenance entries can be finalized with implementation, but this information is required. The execution specification adds source-adaptation, job, capture-completeness, and recovery evidence within those provenance sections. Calibration bundle identity must use available bundle metadata and identify unavailable provenance explicitly; a directory path alone does not establish unchanged trained contents.

Lab staff explicitly commit/push the two portable files. Developers pull them on development machines. The shell does not commit or push automatically. Images, occupation arrays, trained bundles, and full input snapshots are not copied into Git reports by default. Configuration changes are described in the report; large scientific outputs stay local.
