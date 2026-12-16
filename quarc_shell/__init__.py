"""Operation-level interface to the existing Quarc/Observe experiment workflow.

The adapter and runner are implemented. Importing this package does not load
Qibolab, Quarc, Observe, or experiment modules, access instruments, or write files.
"""

from .adapter import run_experiment

__all__ = ["run_experiment"]
