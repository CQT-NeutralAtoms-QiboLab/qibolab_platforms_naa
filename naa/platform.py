"""Neutral-atom (NAA) qibolab platform — FIRST BACKBONE DRAFT.

The STEP 1..7 numbering used in the comments below refers to the "seven-step body"
platform skeleton documented in (both under naa/docs_naa/platform_naa/):
    QIBO_PLATFORM_ONBOARDING_2.md  -> section 6 "What a platform actually is"
    QIBO_PLATFORM_ONBOARDING.md    -> section 5 "Anatomy of a minimal platform" (fuller)

Status: skeleton only. It declares the control channels (AOD tweezer tones) and
loads, but it cannot execute yet because the controller (step 6) is intentionally
left empty pending a decision. See:
    naa/docs_naa/platform_naa/naa_platform_controller_qm_decisions.md

Design principle we are holding to (do NOT entangle these two layers):
  * LAYER 1 — tones -> channels .... the control layer, done here (steps 3/5).
  * LAYER 2 — site  -> qubit ........ a separate, deferred physics decision.
    In the rearrangement code there are no qubits yet; tones just move atoms.
    So `qubits` stays empty/provisional here on purpose (step 4).
"""

import pathlib

from qibolab import Channel, Hardware, Qubit  # Channel is the NEUTRAL base abstraction

# ---------------------------------------------------------------- STEP 1: anchor
FOLDER = pathlib.Path(__file__).parent
NAME = "naa"

# --------------------------------------------- STEP 2: custom config/channel kinds
# TODO(step 2): a tweezer tone needs a channel/config kind that carries an
# intermediate FREQUENCY. qibolab's built-in DcChannel/DcConfig has NO frequency
# field, so we cannot reuse it (see the decisions doc, "Part 2 findings").
# This will be introduced together with the controller decision (step 6):
#     ConfigKinds.extend([...])
# Left empty for now.


# ---------------------------------------------------------- STEP 5 (data): the tones
# Mirrors the colleague's (Nandan's) proven QUA config. Each AOD tone is ONE tone;
# tones sharing an AOD share a physical port but have distinct frequencies.
#   Columns: IF_01 = 100 MHz, spacing -10 MHz, on LF-FEM 1, analog port 1
#   Rows:    IF_01 =  50 MHz, spacing -10 MHz, on LF-FEM 1, analog port 2
# NOTE: the `frequency` below has no home in the Channel yet (see STEP 2); it is
# recorded here so it can flow into parameters.json once the config kind exists.
N_COLS = 8
N_ROWS = 8
DEVICE = "con1/1"  # OPX1000 convention: "{controller}/{fem_number}" (LF-FEM 1)
COL_PORT = "1"
ROW_PORT = "2"

tone_specs = {
    **{f"col/{i + 1}": {"device": DEVICE, "path": COL_PORT, "frequency": 100e6 - 10e6 * i}
       for i in range(N_COLS)},
    **{f"row/{i + 1}": {"device": DEVICE, "path": ROW_PORT, "frequency": 50e6 - 10e6 * i}
       for i in range(N_ROWS)},
}


def create() -> Hardware:
    """Build the NAA hardware description.

    Returns a :class:`Hardware` (not a full :class:`Platform`) so that qibolab can
    generate/attach ``parameters.json`` itself, and so ``reset_parameters`` works.
    """

    # -------------------------------------------- STEP 3/5: tones -> channels
    # LAYER 1. Each tone becomes a neutral Channel (device + port only). Frequency
    # is intentionally NOT set here (no field for it yet — see STEP 2).
    channels: dict[str, Channel] = {
        tone_id: Channel(device=spec["device"], path=spec["path"])
        for tone_id, spec in tone_specs.items()
    }

    # ------------------------------------------------- STEP 4: qubits / couplers
    # LAYER 2 — DEFERRED ON PURPOSE. "What is a qubit here / how sites become
    # qubits" is a separate physics decision we will revisit as its own iteration.
    # Keeping it empty now so the backbone advances without prejudging it.
    qubits: dict[object, Qubit] = {}
    couplers: dict[object, Qubit] = {}

    # ------------------------------------------------------- STEP 6: THE CONTROLLER
    # >>> INTENTIONALLY LEFT EMPTY — DECISION PENDING <<<
    # The driver that turns a PulseSequence into real (or simulated) instructions
    # goes here. No existing qibolab controller fits NAA out of the box (the QM
    # driver cannot give a single-input tone its own frequency). The choice between
    #   (A) a stub, (B) a custom NaaController, (C) extending qibolab's QmController
    # is pending colleague input. Full status + reasoning:
    #     naa/docs_naa/platform_naa/naa_platform_controller_qm_decisions.md
    # Once decided, instantiate the controller with the `channels` built above, e.g.:
    #     instruments = {"opx": <Controller>(address="...:...", channels=channels)}
    instruments: dict[str, object] = {}
    _ = channels  # built and ready to hand to the controller once step 6 is decided

    return Hardware(instruments=instruments, qubits=qubits, couplers=couplers)
