"""Research-only unit confirmation for controlled, flat STEP test exports. No converter or MCP tool."""
from hashlib import sha256
import json
from pathlib import Path
import re
from stat import FILE_ATTRIBUTE_REPARSE_POINT, S_ISREG
from tempfile import TemporaryDirectory
from uuid import uuid4


LIMIT = 4 * 1024 * 1024
TOKEN = b'"units":"unknown"'


def digest(data):
    return sha256(data).hexdigest()


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def read_checked(path):
    stat = path.lstat()
    if (not S_ISREG(stat.st_mode) or stat.st_nlink != 1
            or getattr(stat, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
            or not 0 < stat.st_size <= LIMIT):
        raise ValueError("Unexpected fixture file")
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    if len(data) != stat.st_size:
        raise ValueError("Fixture size changed")
    return data


class Session:
    """One instance per stdio session, in a private TemporaryDirectory owned by the test."""

    def __init__(self, scratch: Path, output: Path):
        self.scratch = scratch.resolve(strict=True)
        self.output = output.resolve(strict=True)
        self._imports = {}

    def register(self, summary):
        # Called by the harness for the original server response, never from a confirmation request.
        key = summary["manifestPath"]
        path = Path(key)
        if (key in self._imports or path.parent.parent != self.scratch or path.name != "pair.mm.json"
                or path.resolve(strict=True) != path or summary["temporary"] is not True
                or summary["units"] != "unknown" or summary["geometryChecked"] is not False
                or summary["modelCount"] not in (2, 4)
                or any(not re.fullmatch("[0-9a-f]{64}", summary[k]) for k in ("manifestSha256", "sourceSha256"))):
            raise ValueError("Unexpected import")
        self._imports[key] = dict(summary)

    def confirm(self, path, manifestSha256, units=None):
        if units != "mm":
            raise ValueError("Explicit millimetres required")
        receipt = self._imports.get(path)
        if receipt is None or manifestSha256 != receipt["manifestSha256"]:
            raise ValueError("Unknown import or stale manifest hash")
        source = Path(path)
        try:
            if source.resolve(strict=True) != source:
                raise ValueError("Redirected import")
            raw = read_checked(source)
            if digest(raw) != manifestSha256:
                raise ValueError("Manifest changed")
            data = json.loads(raw, object_pairs_hook=unique)
            if (data["schema"] != "mm.assembly/1" or data["units"] != "unknown"
                    or data["diagnostics"] != [] or receipt["diagnosticCount"] != 0
                    or len(data["nodes"]) != receipt["nodeCount"] or len(data["models"]) != receipt["modelCount"]):
                raise ValueError("Incomplete import")
            assets = {}
            for model in data["models"]:
                name = model["path"]
                if not re.fullmatch(r"[a-f0-9]{32}\.OSD", name) or name in assets:
                    raise ValueError("Unexpected image name")
                payload = read_checked(source.parent / name)
                if digest(payload) != model["sha256"]:
                    raise ValueError("Image changed")
                assets[name] = payload
            if (sorted(n["model"] for n in data["nodes"] if n["model"] is not None) != sorted(assets)
                    or {p.name for p in source.parent.iterdir()} != {source.name, *assets}):
                raise ValueError("Unexpected input set")
        except (OSError, KeyError, TypeError) as exc:
            raise ValueError("Invalid fixture package") from exc

        # The current worker emits compact JSON. Preserve every other byte, including escapes.
        updated = raw.replace(TOKEN, b'"units":"mm"', 1)
        if raw.count(TOKEN) != 1 or json.loads(updated, object_pairs_hook=unique) != dict(data, units="mm"):
            raise ValueError("Unexpected manifest encoding")
        destination = self.output / uuid4().hex
        with TemporaryDirectory(dir=self.output) as stage:
            folder = Path(stage) / "copy"
            folder.mkdir()
            for name, payload in {**assets, source.name: updated}.items():
                with (folder / name).open("xb") as stream:
                    stream.write(payload)
                if read_checked(folder / name) != payload:
                    raise ValueError("Copy verification failed")
            folder.rename(destination)
        return dict(sourceSha256=receipt["sourceSha256"], inputManifestSha256=manifestSha256,
                    manifestPath=str(destination / source.name), manifestSha256=digest(updated),
                    units="mm", temporary=True)
