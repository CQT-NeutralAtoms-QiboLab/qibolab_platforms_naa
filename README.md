# qibolab_platforms_naa

Qibolab platform(s) for the **neutral-atom (NAA)** quantum computer under development.

Follows the qiboteam platform-repo convention (cf. `qibolab_platforms_nqch`): this
repository is a directory of platform folders, each discoverable by name.

```
qibolab_platforms_naa/          <- point QIBOLAB_PLATFORMS at THIS directory
|- naa/                         <- platform name -> create_platform("naa")
|  |- platform.py               <- create()  (FIRST BACKBONE DRAFT)
|  |- parameters.json           <- settings / configs / native_gates (minimal for now)
|- _tests/
|  |- test_platforms.py         <- "does it load" smoke test
|- README.md
```

## Status — first backbone draft

This is a **skeleton**, not a working platform yet. It declares the control channels
(AOD tweezer tones) and loads, but it **cannot execute pulses**: the controller
(the driver) is intentionally left empty pending a decision.

- **Done:** tones -> channels (the control layer). Each AOD RF tone from the
  colleague's proven QUA chirp code maps to one qibolab `Channel`.
- **Deferred (separate iteration):** the site -> qubit question (what a "qubit" is
  for this machine). `qubits` is empty on purpose; do not entangle it with the
  backbone.
- **Pending decision:** how to build the controller, fully or trying to at the same time expand the current qm dirver.

## Usage

```bash
export QIBOLAB_PLATFORMS=/Users/elis/Desktop/PROJECTS/Quantum/forks-CQT-S14/qibolab_platforms_naa
```

```python
from qibolab import create_platform
platform = create_platform("naa")   # loads; execution not wired yet
```

Run the smoke test:

```bash
pytest _tests/
```
