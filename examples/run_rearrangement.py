"""Run calibration or rearrangement through the local Quarc shell adapter."""

import argparse
import json
from pathlib import Path
import sys

# Support direct execution from any working directory in a source checkout.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quarc_shell.adapter import run_experiment
from quarc_shell.contracts import ShellError


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", required=True, type=Path, help="Local installation settings JSON.")
    parser.add_argument("--mode", required=True, choices=("rearrangement", "calibration"))
    parser.add_argument("--shots", required=True, type=int)
    acceptance = parser.add_mutually_exclusive_group()
    acceptance.add_argument("--accept-calibration", dest="accept_calibration", action="store_const", const=True, default=None)
    acceptance.add_argument("--reject-calibration", dest="accept_calibration", action="store_const", const=False)
    args = parser.parse_args(argv)
    if args.shots <= 0:
        parser.error("--shots must be positive.")
    if args.mode == "calibration" and args.accept_calibration is None:
        parser.error("Calibration requires --accept-calibration or --reject-calibration.")
    if args.mode == "rearrangement" and args.accept_calibration is not None:
        parser.error("Calibration acceptance flags apply only to calibration mode.")
    print(f"Requesting mode={args.mode}, shots={args.shots}, accept_calibration={args.accept_calibration}", file=sys.stderr)
    try:
        result = run_experiment(args.settings, mode=args.mode, shots=args.shots, accept_calibration=args.accept_calibration)
    except (ShellError, OSError, ValueError) as error:
        print(f"Shell could not submit/finalize the request: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0 if result["status"] == "succeeded" else 130 if result["status"] == "interrupted" else 1


if __name__ == "__main__":
    raise SystemExit(main())
