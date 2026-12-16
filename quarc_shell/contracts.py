"""Dependency-free request validation shared by the runner and adapter."""

from dataclasses import asdict, dataclass
import math
import os
from pathlib import Path
import re

SCHEMA_VERSION = 1
RUN_ID = re.compile(r"[A-Za-z0-9_-]{1,80}\Z", re.ASCII)

# Half-open AOD row/column bounds on the existing 21x21 classifier grid.
# Keep the original target for compatibility with saved configurations.
TARGET_WINDOWS = ((0, 21, 5, 15), (7, 14, 7, 14))
TARGET_SUMMARIES = tuple(
    {"rows": r1 - r0, "columns": c1 - c0, "sites": (r1 - r0) * (c1 - c0)}
    for r0, r1, c0, c1 in TARGET_WINDOWS
)


def target_summary(target):
    """Validate a reviewed target matrix and describe it without changing it."""
    valid = (isinstance(target, list) and len(target) == 21
             and all(isinstance(row, list) and len(row) == 21
                     and all(type(x) in (int, bool) and x in (0, 1) for x in row)
                     for row in target))
    if valid:
        for bounds, summary in zip(TARGET_WINDOWS, TARGET_SUMMARIES):
            r0, r1, c0, c1 = bounds
            expected = [[int(r0 <= r < r1 and c0 <= c < c1) for c in range(21)] for r in range(21)]
            if target == expected:
                return dict(summary)
    raise ShellError("configuration_error", "setup",
                     "Expected the filled 21×10 target (rows 0–20, columns 5–14), "
                     "or the legacy centered 7×7 target, in the 21×21 grid.")


class ShellError(Exception):
    """An actionable execution error with a stable report code and stage."""

    def __init__(self, code, stage, message):
        super().__init__(message)
        self.code, self.stage = code, stage

    def record(self):
        return {"code": self.code, "stage": self.stage, "message": str(self)}


@dataclass(frozen=True)
class Request:
    schema_version: int
    run_id: str
    mode: str
    shots: int
    accept_calibration: bool

    @classmethod
    def parse(cls, value):
        fields = {"schema_version", "run_id", "mode", "shots", "accept_calibration"}
        valid = (
            isinstance(value, dict) and set(value) == fields
            and type(value["schema_version"]) is int
            and value["schema_version"] == SCHEMA_VERSION
            and isinstance(value["run_id"], str) and RUN_ID.fullmatch(value["run_id"])
            and value["mode"] in ("calibration", "rearrangement")
            and type(value["shots"]) is int and value["shots"] > 0
            and type(value["accept_calibration"]) is bool
            and (value["mode"] == "calibration" or not value["accept_calibration"])
        )
        if not valid:
            raise ShellError("invalid_request", "validation", "Invalid version 1 request; see docs/quarc_shell_contract.md.")
        return cls(**value)

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True)
class Settings:
    python_executable: Path
    qm_checkout: Path
    lab_checkout: Path
    run_timeout_seconds: float | None = None

    @classmethod
    def parse(cls, value):
        required = {"python_executable", "qm_checkout", "lab_checkout"}
        if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - {"run_timeout_seconds"}:
            raise ShellError("configuration_error", "setup", "Installation settings require python_executable, qm_checkout, and lab_checkout.")
        paths = {}
        for name in required:
            raw = value[name]
            if not isinstance(raw, str) or not Path(raw).is_absolute():
                raise ShellError("configuration_error", "setup", f"{name} must be an absolute path.")
            # Resolving a venv's executable symlink loses its environment identity.
            paths[name] = Path(os.path.abspath(raw)) if name == "python_executable" else Path(raw).resolve()
        timeout = value.get("run_timeout_seconds")
        if timeout is not None and (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0):
            raise ShellError("configuration_error", "setup", "run_timeout_seconds must be positive and finite, or null.")
        return cls(**paths, run_timeout_seconds=timeout)
