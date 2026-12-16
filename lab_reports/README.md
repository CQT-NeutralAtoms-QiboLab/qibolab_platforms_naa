# Lab execution reports

The runner writes portable diagnostics here:

```text
lab_reports/
  <run_id>/
    execution.log
    report.json
```

Each run uses a unique ID. The log records execution output and errors; the
report records the request, outcome, code versions, configuration references,
and lab-local result paths. These files must also cover early launch failures.

Lab operators explicitly commit and push the report directory for a run.
Developers pull those reports for diagnosis. The shell does not commit or push.

The local ignore rules allow `execution.log` and `report.json` while excluding
other generated files. Images, arrays, classifier bundles, input snapshots, and
installation settings belong on the lab PC, outside this report directory.
Paths in a report identify lab-local files; pulling the report does not transfer
the referenced files.

The full shell record remains under
`<qm_checkout>/observe-work/data_local/shell_runs/<run_id>/`. Existing experiment
outputs remain in their original `observe-work/data_local/` folders.

See the [contract](../docs/quarc_shell_contract.md) and
[execution specification](../docs/quarc_shell_execution.md) for report contents
and failure handling. The adapter reserves the report before starting the runner
so an unavailable interpreter also produces diagnostics. See the
[adapter guide](../docs/quarc_shell_adapter.md) and
[runner guide](../docs/quarc_shell_runner.md).
