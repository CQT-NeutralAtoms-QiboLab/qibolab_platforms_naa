# qibolab_platforms_naa

Qibolab platform(s) for the **neutral-atom (NAA)** quantum computer, driven by a
Quantum Machines **OPX1000 (LF-FEM)**.

Follows the qiboteam platform-repo convention (cf. `qibolab_platforms_nqch`): this
repository is a directory of platform folders, each discoverable by name.

```
qibolab_platforms_naa/          <- point QIBOLAB_PLATFORMS at THIS directory
|- naa/                         <- platform name -> create_platform("naa")
|  |- platform.py               <- create() -> Platform.load(...)
|  |- parameters.json           <- settings / configs (tones, triggers, acquisition) / pulses
|- _tests/
|  |- test_platforms.py         <- "does it load" smoke test
|  |- test_naa_platform.py      <- structure + end-to-end chirp+sweep tests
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

**Current scale:** `N_TWEEZERS = 3` (a 3×3 grid), set by a single constant in
`naa/platform.py`; raise it (and add the corresponding frequencies) for the full
array. Column tones sit at 100/90/80 MHz, rows at 50/40/30 MHz.

## Dependency

This platform requires the **`cqt-naa-qibolab` fork** (branch `eo/refactor_1`),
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
