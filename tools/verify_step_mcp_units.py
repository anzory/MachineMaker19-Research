"""Check the three pinned Pair length variants and isolated substitutions through MCP."""
import argparse
from hashlib import sha256
from itertools import permutations
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from step_pair import step_assembly
from verify_step_csharp import inspect_exchange, inspect_layout
from verify_step_fixed_pin import call, snapshot
from verify_step_import_mcp import IMPORT, VERSIONS, import_step, read_package, stdio_session
from verify_step_units import SCALES, measure


PINS = {
    "mm": (3757, "ba441a7c8096fdaf5e0a82a1860688ba11be547af091eb50131e10b2ef5db2e0"),
    "cm": (3757, "a9d85e3bbdb4fc190ef883058bfea3fdd08f1b7519cc421fb61e348d92c6fa59"),
    "m": (3751, "20d1aebcb24b5ae5657fd4c8c1f5d0884e65dacff328edc54a8474dcfc1577a8"),
}


def verify_mixed(send, args, rows, models, dest):
    path = Path(args["path"])
    for bad, row in enumerate(rows):
        copy = copytree(path.parent, dest / str(bad)) / path.name
        image = copy.parent / row["model"]
        other = models[row["model"]]
        if image.stat().st_size != len(other) or image.read_bytes() == other:
            raise ValueError("Expected distinct models of equal size")
        image.write_bytes(other)
        report = call(send, "inspect_machine_layout", dict(args, path=str(copy)))
        expected = [dict(r, status="OSD_DIGEST_MISMATCH" if i == bad else "ok")
                    for i, r in enumerate(rows)]
        if (report["assignments"] != expected or report["geometryChecked"] or report["assemblyComplete"]
                or report["units"] != "unknown" or report["millimetresDeclared"] or report["diagnostics"]):
            raise ValueError(f"Incorrect OSD substitution report for {dest.name} index {bad}")


def verify(server, version, root):
    work, scratch = root / "STEP inputs", root / "server temp"
    work.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {unit: step_assembly(unit) for unit in PINS}
    paths = {unit: work / f"Pair {unit}.step" for unit in PINS}
    for unit, source in sources.items():
        if (len(source), sha256(source).hexdigest()) != PINS[unit]:
            raise ValueError(f"Unexpected synthetic STEP for {unit}")
        paths[unit].write_bytes(source)
    before = snapshot(work)
    exports, plans, saved = {}, {}, {}
    tree = None
    with stdio_session(server, installation, work, scratch) as send:
        for unit, other in permutations(PINS, 2):
            call(send, IMPORT, dict(path=str(paths[unit]), sourceSha256=PINS[other][1]), "STEP_DIGEST_MISMATCH")
        for unit, source in sources.items():
            summary = import_step(send, paths[unit], PINS[unit][1])
            path, data, models = read_package(summary, scratch, source, version, "Pair")
            if path.parent in saved or (tree is not None and tree != data["nodes"]):
                raise ValueError("Unexpected shared directory or different tree across unit variants")
            tree = data["nodes"]
            saved[path.parent] = snapshot(path.parent)
            leaves = [node for node in tree if node["model"] is not None]
            rows = [dict(nodeId=node["id"], target=t, model=node["model"])
                    for node, t in zip(leaves, "XZ", strict=True)]
            if {r["model"] for r in rows} != set(models):
                raise ValueError("Expected one OSD per Pair occurrence")
            for index, row in enumerate(rows):
                mesh = models[row["model"]]
                lengths, shift, point, n, lines, error = measure(mesh, index, SCALES[unit])
                if (len(mesh), n, lines) != VERSIONS[version][2][:3]:
                    raise ValueError("Unexpected OSD size or vertex counts")
                print(version, unit, row["target"], lengths, shift, point, error)
            inspect_exchange(send, path, data)
            args = inspect_layout(send, path, rows, manifest_pin=summary["manifestSha256"])
            exports[unit] = models
            plans[unit] = args, rows

        for unit, other in permutations(PINS, 2):
            args, rows = plans[unit]
            stale = dict(args, path=plans[other][0]["path"])
            call(send, "inspect_machine_layout", stale, "LAYOUT_MANIFEST_MISMATCH")
            verify_mixed(send, args, rows, exports[other], root / f"{unit}-from-{other}")
        for args, rows in plans.values():
            inspect_layout(send, Path(args["path"]), rows, manifest_pin=args["layout"]["manifestSha256"])
        if any(snapshot(folder) != original for folder, original in saved.items()):
            raise ValueError("Import package changed before EOF")

    if (snapshot(work) != before or any(folder.exists() for folder in saved)
            or list(scratch.glob("MachineMakerStepJob-*"))):
        raise ValueError("Changed source or incomplete EOF cleanup")
    print(version, "3 scales, 6 wrong STEP hashes, 6 stale layouts, 12 OSD substitutions and cleanup verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    dll = args.server.resolve(strict=True)
    with TemporaryDirectory(prefix="mm-step-mcp-units-") as temp:
        for version in (args.version,) if args.version else VERSIONS:
            verify(dll, version, Path(temp).resolve() / version)
