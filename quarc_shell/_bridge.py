"""Source-version-specific adaptation of the existing launcher in memory only."""

import ast
from contextlib import contextmanager
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import sys

from .contracts import ShellError
from ._files import digest
from ._source_fingerprints import REVIEWED_STRUCTURE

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

# QM cqt-dev a4aa152 with lab cqt-dev f50126e. The lab's three pinned
# submission sources are unchanged from the initial reference. Its updated
# YAML/registry remain data inputs validated by the runner.
LAB_20261215 = {
    ("qm", "observe-work/final_tof_sequence.py"): "a3a8f478d07c05c3f373ac8b38496be65e2032b930bbc82cbacb03af3de45507",
    ("qm", "observe-work/app/impl/tof_experiment.py"): "042cc400319e495c395fff74b78149400a683dc7575fb0fe2d2fbddbb6e2ebaa",
    ("qm", "observe-work/shared.py"): "6205a4133a05afb85e9f768105450a364734394c19e935d0eeeb47c31c963cd5",
}

def structure_digest(source, path):
    """Ignore formatting/comments and only defaults replaced before execution."""
    relative = Path(path).as_posix()
    if relative.endswith("observe-work/final_tof_sequence.py"):
        tree = adapted_tree(source, path, {
            "CQT_NAA_ROOT": Path("/__quarc_shell__/lab"),
            "CALIBRATE": False,
            "CALIBRATION_BUNDLE_DIR": Path("/__quarc_shell__/bundle"),
        }, host=True)
    elif relative.endswith("observe-work/app/impl/tof_experiment.py"):
        tree = adapted_tree(source, path, {"CQT_NAA_ROOT": Path("/__quarc_shell__/lab")})
    else:
        tree = ast.parse(source, filename=str(path))

    def normalized(node):
        if isinstance(node, ast.AST):
            # Empty optional fields can differ between Python minor versions.
            # Source locations are AST attributes, not fields, and are omitted.
            return [type(node).__name__, {
                name: normalized(value) for name, value in ast.iter_fields(node)
                if value is not None and value != []
                and not (isinstance(node, (ast.Import, ast.ImportFrom))
                         and name == "is_lazy" and value == 0)
            }]
        if isinstance(node, list):
            return [normalized(value) for value in node]
        return repr(node)

    return digest(json.dumps(normalized(tree), sort_keys=True, ensure_ascii=True).encode())


def check_sources(qm, lab):
    profiles = [SUPPORTED]
    for snapshot in (LAB_20261125, LAB_20261215):
        if snapshot.keys() <= SUPPORTED.keys():
            profiles.append(SUPPORTED | snapshot)
    hashes, matching_profiles = {}, set(range(len(profiles)))
    for repo, relative in SUPPORTED:
        path = (qm if repo == "qm" else lab) / relative
        if not path.is_file():
            raise ShellError("missing_path", "setup", f"Missing supported source: {path}")
        raw = path.read_bytes()
        actual = digest(raw)
        hashes[str(path)] = actual
        try:
            structure = structure_digest(raw, path)
        except (SyntaxError, ValueError) as error:
            raise ShellError("configuration_error", "setup", f"Cannot parse experiment source {path}: {error}") from error
        matches = {
            i for i, profile in enumerate(profiles)
            if structure == REVIEWED_STRUCTURE.get(profile[repo, relative])
            or (profile[repo, relative] not in REVIEWED_STRUCTURE and actual == profile[repo, relative])
        }
        if not matches:
            raise ShellError("configuration_error", "setup",
                             f"Experiment instructions changed in {path} (sha256 {actual}). "
                             "Comments, formatting and defaults replaced by the shell are allowed; "
                             "other code changes require compatibility review.")
        matching_profiles &= matches
    if not matching_profiles:
        raise ShellError("configuration_error", "setup", "Unsupported source combination: final_tof_sequence.py, app/impl/tof_experiment.py and shared.py must match the same reviewed snapshot.")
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
        raise ShellError("configuration_error", "setup", f"Required settings must each have exactly one top-level assignment in {path}: {counts}")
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
                    raise ShellError("configuration_error", "setup", "Unexpected calibration acceptance prompt in the sequence file.")
                calls[name] += 1
                if name == "runner_module.run":
                    node.args.insert(0, ast.Name(id="runner_module", ctx=ast.Load()))
                elif name != "input":
                    node.args.insert(0, node.func)
                node.func = ast.Attribute(value=ast.Name(id="_shell", ctx=ast.Load()), attr=targets[name], ctx=ast.Load())
                return node

        tree = Calls().visit(tree)
        if any(value != 1 for value in calls.values()):
            raise ShellError("configuration_error", "setup", f"Required sequence execution calls must each occur exactly once: {calls}")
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
