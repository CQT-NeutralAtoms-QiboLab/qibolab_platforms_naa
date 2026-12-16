"""Additional offline format and cleanup checks for the validation phase."""

from pathlib import Path
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from quarc_shell.adapter import _occupation
from quarc_shell._experiment import Experiment
from quarc_shell._files import read_json
from quarc_shell.contracts import ShellError


class ArrayFormatTests(unittest.TestCase):
    def test_numpy_written_formats_endianness_and_numeric_types(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "array.npy"
            for version in ((1, 0), (2, 0), (3, 0)):
                for dtype in ("bool", "<i8", ">i8", "<u2", ">f4"):
                    with self.subTest(version=version, dtype=dtype):
                        value = np.zeros((1, 21, 21), dtype=dtype)
                        value[:, 7:14, 7:14] = 1
                        with path.open("wb") as stream:
                            np.lib.format.write_array(stream, value, version=version)
                        _occupation(path, value.shape)

    def test_nonbinary_nonfinite_and_object_arrays_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "array.npy"
            for value in (2, float("nan"), float("inf"), "object"):
                with self.subTest(value=value):
                    data = np.full((1, 21, 21), value, dtype=object if value == "object" else float)
                    np.save(path, data)
                    with self.assertRaises(ShellError): _occupation(path, data.shape)

    def test_duplicate_json_fields_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "input.json"
            path.write_text('{"shots": 1, "shots": 100}')
            with self.assertRaisesRegex(ValueError, "Duplicate JSON key"):
                read_json(path)


class CleanupTests(unittest.TestCase):
    def test_artiq_cleanup_is_attempted_even_when_qm_stop_fails(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "experiments/runners/launcher_config.yaml"
            config.parent.mkdir(parents=True)
            config.write_text("master_host: localhost\nschedule_port: 3251\n")
            calls = []
            live = {27: {}}
            class Client:
                def __init__(self, *args): pass
                def get_status(self): return live.copy()
                def request_termination(self, rid):
                    calls.append(rid)
                    live.pop(rid)
                def close_rpc(self): calls.append("close")
            def stop(): raise RuntimeError("synthetic QM stop error")
            session = SimpleNamespace(job=SimpleNamespace(stop=stop), job_stopped=False,
                                      artiq_attempted=True, artiq_finished=False, rid=27,
                                      deploy_attempted=True, settings=SimpleNamespace(lab_checkout=root))
            package = ModuleType("sipyco")
            package.__path__ = []
            rpc = ModuleType("sipyco.pc_rpc")
            rpc.Client = Client
            with patch.dict("sys.modules", {"sipyco": package, "sipyco.pc_rpc": rpc}):
                with self.assertRaisesRegex(ShellError, "synthetic QM stop error"):
                    Experiment.settle_hardware(session)
            self.assertEqual(calls, [27, "close"])
            self.assertTrue(session.artiq_finished)

    def test_unknown_submission_is_not_treated_as_finished(self):
        session = SimpleNamespace(job=None, job_stopped=False, artiq_attempted=True,
                                  artiq_finished=False, rid=None, deploy_attempted=False)
        with self.assertRaisesRegex(ShellError, "submission outcome is unknown"):
            Experiment.settle_hardware(session)


if __name__ == "__main__":
    unittest.main()
