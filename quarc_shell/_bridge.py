"""Source-version-specific adaptation of the existing launcher in memory only."""

import ast
from contextlib import contextmanager
import importlib.abc
import importlib.util
import os
from pathlib import Path
import sys

from .contracts import ShellError
from ._files import digest

SUPPORTED = {
    ("qm", "observe-work/final_tof_sequence.py"): "b4c2f939e9a98bdaf67fa9cd857688d81a7900d558ee5a62f0e64ac3c3b3f1e6",
    ("qm", "observe-work/app/impl/tof_experiment.py"): "9cfeca0d3b9833cf5171cde49091a7385ed77eef68802a7c18d8a9ea6d9dd08a",
    ("qm", "observe-work/shared.py"): "1d1414cb1f6d575186cc5469beda44a06b13acfd5d70673b5d7c4bef0ae55341",
    ("lab", "experiments/tof_tweezer/tof_tweezer_run.py"): "f3eadc70ffb116357e1c32b014bb842ef897c27cb90ef33e36ebf964357a755a",
    ("lab", "experiments/runners/scheduler.py"): "f951a253b466a86ceb1620a68a4b18f4319e927c675b9b9c9d42b4196b953bdc",
    ("lab", "experiments/runners/artiq_submit.py"): "082e55b1b111c3ac54a6e84e17c04c25c2581a13e390c382291bcca6cdbda437",
}

# Reviewed lab snapshot supplied on 25 November 2026. These two files must
# travel together; accepting each digest independently would allow unreviewed
# mixtures of old and new experiment code. The other four pins stay unchanged.
LAB_20261125 = {
    ("qm", "observe-work/final_tof_sequence.py"): "e86e214c40408e7c00f48869a404d67a312b849d9a302519883b4c4261a71ae9",
    ("qm", "observe-work/app/impl/tof_experiment.py"): "a65e60e73a26d314ff698ce46efc8460860b571760788e3f3df0a4a936bb8b7c",
}


def check_sources(qm, lab):
    profiles = [SUPPORTED]
    if LAB_20261125.keys() <= SUPPORTED.keys():
        profiles.append(SUPPORTED | LAB_20261125)
    hashes, observed = {}, {}
    for repo, relative in SUPPORTED:
        path = (qm if repo == "qm" else lab) / relative
        if not path.is_file():
            raise ShellError("missing_path", "setup", f"Missing supported source: {path}")
        actual = digest(path.read_bytes())
        hashes[str(path)] = actual
        observed[repo, relative] = actual
        if not any(actual == profile[repo, relative] for profile in profiles):
            raise ShellError("configuration_error", "setup", f"Unsupported source version: {path} (sha256 {actual}). Review the bridge before running this revision.")
    if observed not in profiles:
        raise ShellError("configuration_error", "setup", "Unsupported source combination: final_tof_sequence.py and app/impl/tof_experiment.py must match the same reviewed snapshot. Update both files together.")
    return hashes


def adapted_tree(source, path, replacements, host=False):
    tree = ast.parse(source, filename=str(path))
    counts = {name: 0 for name in replacements}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in replacements:
                value = replacements[name]
                node.value = ast.parse(f"Path({str(value)!r})" if isinstance(value, Path) else repr(value), mode="eval").body
                counts[name] += 1
    if any(value != 1 for value in counts.values()):
        raise ShellError("configuration_error", "setup", f"Unexpected setting assignments in {path}: {counts}")
    if host:
        targets = {
            "quarc.run": "deploy", "runner_module.run": "artiq",
            "capture_frames_async": "capture", "default_output_dir": "output",
            "calibrate_atom_classifier": "calibrate", "input": "accept",
        }
        calls = {name: 0 for name in targets}

        class Calls(ast.NodeTransformer):
            def visit_Call(self, node):
                self.generic_visit(node)
                name = ast.unparse(node.func)
                if name not in targets:
                    return node
                if name == "input" and (len(node.args) != 1 or not isinstance(node.args[0], ast.Constant)
                                        or node.args[0].value != "Accept calibration bundle? (y/n) "):
                    raise ShellError("configuration_error", "setup", "Unexpected launcher input prompt.")
                calls[name] += 1
                if name == "runner_module.run":
                    node.args.insert(0, ast.Name(id="runner_module", ctx=ast.Load()))
                elif name != "input":
                    node.args.insert(0, node.func)
                node.func = ast.Attribute(value=ast.Name(id="_shell", ctx=ast.Load()), attr=targets[name], ctx=ast.Load())
                return node

        tree = Calls().visit(tree)
        if any(value != 1 for value in calls.values()):
            raise ShellError("configuration_error", "setup", f"Unexpected launcher call sites: {calls}")
    return ast.fix_missing_locations(tree)


class _ImplementationLoader(importlib.abc.Loader):
    def __init__(self, path, code):
        self.path, self.code = path, code

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        module.__file__ = str(self.path)
        exec(self.code, module.__dict__)


class _ImplementationFinder(importlib.abc.MetaPathFinder):
    def __init__(self, path, code):
        self.path, self.code = path, code

    def find_spec(self, fullname, path=None, target=None):
        if fullname == "app.impl.tof_experiment":
            return importlib.util.spec_from_file_location(fullname, self.path, loader=_ImplementationLoader(self.path, self.code))
        return None


class Bridge:
    """Compile all scoped changes before any YAML mutation or deployment."""

    def __init__(self, session):
        self.session = session
        self.host = session.work / "final_tof_sequence.py"
        implementation = session.work / "app/impl/tof_experiment.py"
        host_tree = adapted_tree(self.host.read_text(), self.host, {
            "CQT_NAA_ROOT": session.settings.lab_checkout,
            "CALIBRATE": session.request.mode == "calibration",
            "CALIBRATION_BUNDLE_DIR": session.bundle_output,
        }, host=True)
        impl_tree = adapted_tree(implementation.read_text(), implementation, {"CQT_NAA_ROOT": session.settings.lab_checkout})
        self.code = compile(host_tree, str(self.host), "exec")
        self.finder = _ImplementationFinder(implementation, compile(impl_tree, str(implementation), "exec"))
        self.namespace = {"__name__": "__main__", "__file__": str(self.host), "__package__": None, "_shell": session}

    @contextmanager
    def environment(self):
        conflicts = [name for name in ("configuration", "shared", "app", "scheduler", "tof_tweezer_run") if name in sys.modules]
        if conflicts:
            raise ShellError("configuration_error", "setup", f"Runner requires a fresh Python process; modules already loaded: {conflicts}")
        previous_dir, previous_path = Path.cwd(), sys.path[:]
        previous_env = {name: os.environ.get(name) for name in ("CURRENT_ENV", "MPLBACKEND")}
        before = set(sys.modules)
        try:
            os.chdir(self.session.work)
            os.environ.update(CURRENT_ENV="CQT", MPLBACKEND="Agg")
            sys.path.insert(0, str(self.session.work))
            sys.meta_path.insert(0, self.finder)
            yield
        finally:
            if self.finder in sys.meta_path:
                sys.meta_path.remove(self.finder)
            os.chdir(previous_dir)
            sys.path[:] = previous_path
            for name, value in previous_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            # A second invocation in this interpreter must not reuse experiment globals.
            for name in set(sys.modules) - before:
                module = sys.modules.get(name)
                location = getattr(module, "__file__", None)
                if location and any(Path(location).is_relative_to(root) for root in (self.session.work, self.session.settings.lab_checkout)):
                    sys.modules.pop(name, None)

    def execute(self):
        with self.environment():
            exec(self.code, self.namespace)
