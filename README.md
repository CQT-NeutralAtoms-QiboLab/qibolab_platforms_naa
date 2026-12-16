# qibolab_platforms_naa

Software for connecting the Qibo/Qibolab stack to the neutral-atom array (NAA)
controlled with Quantum Machines hardware.

The active development path is the **Qibo-shell**: an operation-level interface
to the lab's existing Quarc/Observe/ARTIQ workflow. It requests rearrangement or
classifier calibration and returns the outcome, diagnostics and output locations.
Quarc continues to orchestrate the experiment and hardware timing.

## Two development approaches

| Approach | Code | Status |
| --- | --- | --- |
| **Qibo-shell** | `quarc_shell/` and `examples/` | Active. Delegates to the existing QM/lab experiment workflow. Development branch: `eo-quarc_shell`. |
| **Direct NAA platform** | `naa/` and `operations/` | Earlier approach, currently parked. Describes hardware channels and runs QUA sorting through the modified Qibolab QM driver. |

The shell does not load `create_platform("naa")`. The earlier platform requires the
[`cqt-naa-qibolab` fork](https://github.com/CQT-NeutralAtoms-QiboLab/cqt-naa-qibolab/tree/develop).

## How the shell works

```text
Example script → Adapter → Separate runner → QM sequence file
                                              ↓
                                    Quarc / Observe + ARTIQ
                                              ↓
                                           Hardware

Result and logs ← Adapter validates outputs ← Runner
```

The adapter supervises the run; a separate runner process isolates experiment
Python state and uses the QM/Observe environment. ARTIQ must already be running.
Execution and scientific outputs remain on the lab PC.

## Repository layout

```text
quarc_shell/    Adapter, runner, request validation and experiment integration
examples/      Command-line entry point for rearrangement and calibration
lab_reports/   Per-run logs and reports that can be shared through GitHub
docs/          Setup, execution, compatibility and validation guides
_tests/        Offline tests and reviewed experiment-source fixtures
naa/           Earlier Qibolab platform definition and parameters
operations/    Earlier platform operations and QUA sorting engines
```

## Getting started

Follow the [lab run instructions](docs/quarc_shell_lab_retest.md) for setup and
both operations, or the [operator PDF](docs/Shell_Run_Instructions_15Dec.pdf),
which also includes settings-file creation.

Required experiment repositories, both on
`cqt-dev`: [QM/Observe](https://github.com/qm-customer-success/customer-cqt-wilkowski/tree/cqt-dev)
and [lab/ARTIQ](https://github.com/cqt-naa/cqt-naa/tree/cqt-dev).

From this checkout, with the lab setup ready and `lab-settings.json` identifying
the QM Python executable and repository paths, a **real hardware run** is:

```bash
python examples/run_rearrangement.py --settings lab-settings.json --mode rearrangement --shots 2
```

For calibration use `--mode calibration` and explicitly choose
`--accept-calibration` or `--reject-calibration`. The command selects the mode;
no sequence-file edits are needed.

Each invocation writes `lab_reports/<run_id>/execution.log` and `report.json`.
Images, occupation arrays and classifier bundles stay at the lab-local paths
recorded in the result. See the [report guide](lab_reports/README.md).

## Developer references

- [Adapter and Python API](docs/quarc_shell_adapter.md): calling the shell and interpreting results.
- [Request/result contract](docs/quarc_shell_contract.md): supported inputs and returned information.
- [Runner and compatibility](docs/quarc_shell_runner.md): experiment integration, file changes and recovery.
- [Validation and lab acceptance](docs/quarc_shell_validation.md): tested behavior, development prerequisites and outstanding hardware checks.

The shell-only offline suite runs from this checkout in the development test
environment, with the reviewed sibling reference checkouts available:

```bash
python -m unittest discover -s _tests -p 'test_quarc_shell_*.py' -v
```

These tests simulate instruments and classifier training. See the validation
guide for recorded results and reference-checkout requirements.

## Current limitations

- Qibo circuit execution and native neutral-atom gates are future work. Today
  the shell exposes rearrangement and classifier calibration.
- The current baseline is a 21×21 classifier grid with a 21×10 target. Supported
  configurations and matching classifier data are checked before execution.
- Compatibility checks tolerate comments, formatting and defaults replaced by
  the shell. Other experiment instruction changes still require review.
- The shell relies on the existing lab installation and services. It provides
  local, synchronous execution, one run at a time per checkout pair.
- The December compatibility update awaits hardware retesting; an earlier
  version was reported to run without errors. Execution success alone does not
  establish atom movement or target filling.
- The parked direct platform has a known loading issue documented in the
  validation guide. Its site-to-qubit layer also remains deferred.
