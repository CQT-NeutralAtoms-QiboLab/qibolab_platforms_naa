"""Local records and recoverable changes to the shared experiment YAML."""

import base64
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .contracts import ShellError


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path):
    # Duplicate keys are ambiguous settings, even though json.loads accepts them.
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    return json.loads(Path(path).read_text(), object_pairs_hook=pairs)


def atomic_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    previous_mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, previous_mode)
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_json(path, value):
    atomic_bytes(path, (json.dumps(value, indent=2, allow_nan=False) + "\n").encode())


@contextmanager
def checkout_lock(root):
    import fcntl
    with (Path(root) / ".quarc_shell.lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ShellError("run_conflict", "setup", f"Another shell run holds {stream.name}.") from error
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def shot_bytes(original, shots):
    """Replace only one YAML scalar, using parser offsets to retain comments."""
    import yaml
    text = original.decode("utf-8")
    tree = yaml.compose(text)
    if not isinstance(tree, yaml.MappingNode):
        raise ShellError("configuration_error", "setup", "Experiment YAML must be a mapping.")
    scans = [node for key, node in tree.value if key.value == "scan"]
    if len(scans) != 1 or not isinstance(scans[0], yaml.MappingNode):
        raise ShellError("configuration_error", "setup", "Expected one scan mapping in the shared YAML.")
    counts = [node for key, node in scans[0].value if key.value == "num_shots"]
    if len(counts) != 1 or not isinstance(counts[0], yaml.ScalarNode):
        raise ShellError("configuration_error", "setup", "Expected one scan.num_shots scalar.")
    node = counts[0]
    # Anchors/aliases would let this edit unexpectedly affect other parameters.
    tokens = list(yaml.scan(text))
    if any(isinstance(token, (yaml.AnchorToken, yaml.AliasToken)) for token in tokens):
        raise ShellError("configuration_error", "setup", "Anchors/aliases are unsupported in the shared YAML.")
    updated = text[:node.start_mark.index] + str(shots) + text[node.end_mark.index:]
    if yaml.safe_load(updated)["scan"]["num_shots"] != shots:
        raise ShellError("configuration_error", "setup", "Shot-count readback failed.")
    return updated.encode("utf-8")


class ShotTransaction:
    """Durable journal survives forced process termination and preserves edits."""

    def __init__(self, path, journal, run_id, shots):
        self.path, self.journal = Path(path), Path(journal)
        self.original = self.path.read_bytes()
        self.temporary = shot_bytes(self.original, shots)
        self.owns_journal = False
        self.record = {
            "run_id": run_id, "yaml_path": str(self.path), "shots": shots,
            "original_base64": base64.b64encode(self.original).decode(),
            "original_sha256": digest(self.original),
            "temporary_sha256": digest(self.temporary), "state": "prepared",
        }

    def apply(self):
        # An adapter can create a recovery marker independently of the worker lock.
        # Never overwrite or later remove a journal this transaction did not create.
        try:
            stream = self.journal.open("x")
        except FileExistsError as error:
            raise ShellError("run_conflict", "setup", f"Recovery required: {self.journal}") from error
        self.owns_journal = True
        with stream:
            json.dump(self.record, stream, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(self.journal.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        atomic_bytes(self.path, self.temporary)

    def restore(self):
        if not self.owns_journal:
            raise ShellError("cleanup_error", "cleanup", "Refusing to restore a journal not owned by this transaction.")
        stored = read_json(self.journal)
        if any(stored.get(key) != self.record[key] for key in ("run_id", "yaml_path", "original_sha256", "temporary_sha256")):
            raise ShellError("cleanup_error", "cleanup", f"Recovery journal ownership changed: {self.journal}")
        current = self.path.read_bytes()
        if current not in (self.original, self.temporary):
            raise ShellError("cleanup_error", "cleanup", f"Shared YAML changed outside this run; not overwriting {self.path}. Recovery: {self.journal}")
        if current != self.original:
            atomic_bytes(self.path, self.original)
        self.record["state"] = "restored"
        write_json(self.journal, self.record)
        self.journal.unlink()
        self.owns_journal = False


def inventory(root):
    root = Path(root)
    return {str(p.relative_to(root)): digest(p.read_bytes()) for p in sorted(root.rglob("*")) if p.is_file()}
