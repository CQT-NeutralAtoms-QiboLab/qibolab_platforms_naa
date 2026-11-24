# qibolab_platforms_naa

Qibolab platform(s) for the **neutral-atom (NAA)** quantum computer, driven by a
Quantum Machines **OPX1000 (LF-FEM)**.

Follows the qiboteam platform-repo convention (cf. `qibolab_platforms_nqch`): this
repository is a directory of platform folders, each discoverable by name.

## Quarc shell development

The separate `quarc_shell/` package provides an operation-level interface to
the existing QM Quarc/Observe/ARTIQ workflow. Its adapter, local runner, and
example caller are implemented and checked offline. The specifications are the
[request/result contract](docs/quarc_shell_contract.md) and
[execution plan](docs/quarc_shell_execution.md).

Use the [example and adapter guide](docs/quarc_shell_adapter.md) to submit
calibration or rearrangement requests. The lower-level worker is described in
the [runner guide](docs/quarc_shell_runner.md). Running either with a valid lab
installation can start the existing experiment; hardware validation is pending.
Portable diagnostics use
[`lab_reports/<run_id>/`](lab_reports/README.md).

See the [offline validation results and lab acceptance procedure](docs/quarc_shell_validation.md)
for tested behavior, remaining hardware checks, and the existing older-platform
test failure reproduced from the branch baseline.

## Existing platform layout

```
qibolab_platforms_naa/          <- point QIBOLAB_PLATFORMS at THIS directory
|- naa/                         <- platform name -> create_platform("naa")
|  |- platform.py               <- create() -> Platform.load(...)
|  |- parameters.json           <- settings / configs (tones, triggers, acquisition) / pulses
|- operations/
|  |- platform_operations.py    <- platform/config bridge + rearrange_atoms()
|  |- qm_sorting/               <- row-by-row QUA sorting engine and macros
|- _tests/
|  |- test_platforms.py         <- "does it load" smoke test
|  |- test_naa_platform.py      <- structure + end-to-end chirp+sweep tests
|  |- test_superset_config.py   <- merged platform/sorting config checks
|  |- test_superset_controller.py <- non-destructive controller config checks
|- README.md
```

## What this platform is

The `naa` platform describes and drives the AOD tweezer array on the OPX1000:

- **AOD tweezer tones** — each column/row tone is a `ToneChannel` (single-input;
  its NCO frequency lives in the tone's `ToneConfig` and sets the AOD
  deflection/position). Tones sharing an AOD share one physical output port but
  have distinct frequencies; each is assigned its own QM real-time core.
- **TTL triggers** — `DigitalChannel`s on dedicated digital ports.
- **Readout** — `AcquisitionChannel`s that probe a column tone.

`create()` returns a full `Platform` (via `Platform.load`), matching the other
qiboteam hardware platforms. It builds the QUA config and is wired to execute on
the OPX1000 — chirped pulses, frequency sweeps, TTL triggers, and acquisition.

**Layer 2 (site -> qubit) is deferred:** `qubits={}`. There is no qubit model yet
— tones simply move atoms, and pulses are addressed directly by channel id.

**Current hardware-facing scale:** the platform declares 14 column tones and 14
logical row tones on one LF-FEM at 1 GS/s. `row_selector_01` has its own `row_AOD`
core. `row_selector_02` through `row_selector_14` share cores pairwise with the
matching column selectors; each pair is used in mutually exclusive sorting phases.
The complete platform therefore still uses 15 distinct real-time cores.

The sorting engine currently models a **20×20 lattice**. With 14 available column
tweezers, its default target is the centered **14×14** region of that lattice. The
lattice dimensions, row-frequency schedule, target construction, chirp timing, and
other experiment specifications live in `operations/qm_sorting/configuration.py`;
the physical FEM, port, core, and channel placement comes from the platform and is
synchronized into the sorting configuration before a rearrangement run.

## Execution model

Platform creation builds a persistent Quantum Machines **superset config**: the
hardware layout generated from `naa/platform.py` and `parameters.json`, merged with
the operations, pulses, waveforms, and integration weights required by the sorting
engine. This allows both supported execution paths to use the same layout and QM
connection:

1. `platform.execute(...)` compiles ordinary Qibolab `PulseSequence` objects for
   direct pulse control, chirps, sweeps, TTL signals, and acquisition.
2. `rearrange_atoms(platform)` builds the selected QUA sorting program and submits it
   directly through the platform's `QmController.execute_raw_qua(...)` seam. Both the
   row-by-row 07 sorter and BTC 08 sorter implement the same platform contract;
   `_BUILDER_FILE` in `operations/platform_operations.py` is the only selector.

In short:

```text
create_platform("naa")
  -> load channels and parameters
  -> build the persistent QM superset config
  -> platform.connect()
  -> platform.execute(...) and/or rearrange_atoms(platform)
  -> fetch QM result streams and reconstruct the final occupation
```

The default rearrangement path is still a prototype in one important respect: it
uses a seeded, synthetic initial occupation matrix unless the caller passes
`atom_initial_occupation`. Occupation will ultimately come from imaging. Legacy
analog occupation detection and raw-ADC diagnostics remain available in the sorting
code for compatibility but are disabled by default and are not used by sorting.

## Dependency

This platform requires the **`cqt-naa-qibolab` fork** (branch `develop`),
which provides the `ToneChannel` / `ToneConfig` core types and the LF-FEM
tone/digital/acquisition support in the Quantum Machines driver. These are not yet
in upstream `qibolab`, so the platform will not load against a stock `qibolab`
install.

Install that fork with the **`qm` extra** (it pulls in the `qm-qua` SDK the driver
needs — `qm-qua` is an optional dependency), e.g. `poetry install --extras qm`.

## Usage

```bash
export QIBOLAB_PLATFORMS=/path/to/qibolab_platforms_naa
```

```python
from qibolab import create_platform

platform = create_platform("naa")   # loads a fully-wired Platform
```

## Tests

```bash
QIBOLAB_PLATFORMS=$(pwd) pytest _tests/
```
