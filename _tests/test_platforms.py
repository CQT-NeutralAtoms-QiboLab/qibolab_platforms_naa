"""Smoke test for the NAA platform backbone.

Crude on purpose: it only asserts the platform folder LOADS (i.e. ``create()``
runs and ``parameters.json`` validates). The fuller qrc-style checks
(``platform.natives.single_qubit[q].RX()`` / ``.MZ()``) cannot run yet because
native gates require a controller (step 6) and a qubit model (layer 2), both
still pending. Extend this test once those land.
"""

import pathlib

from qibolab import Platform, create_platform

REPO = pathlib.Path(__file__).parents[1]


def test_naa_loads(monkeypatch):
    """The backbone platform is discoverable and loads into a Platform object."""
    monkeypatch.setenv("QIBOLAB_PLATFORMS", str(REPO))
    platform = create_platform("naa")
    assert isinstance(platform, Platform)
    assert platform.name == "naa"
