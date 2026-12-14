"""Exercise the Python confirmation proposal between real MCP import and localization calls."""
import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from step_confirmation import Session, digest
from step_pair import step_assembly
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_milling_worker import IDENTITY
from verify_step_csharp import inspect_exchange, inspect_layout
from verify_step_fixed_pin import call
from verify_step_import_mcp import VERSIONS, import_step, read_package, stdio_session, verify_fixture
from verify_step_mcp_units import PINS
from verify_step_units import SCALES, measure


INSPECT, LOCALIZE = "inspect_machine_layout", "localize_milling_poses"


def controls(send, version, kind, summary, scratch, source):
    if kind not in PINS:
        # verify_fixture identifies every Twin occurrence by its four corners, including DC order.
        case, args = verify_fixture(send, summary, scratch, source, version, kind)
        return case.rows, args
    path, data, models = read_package(summary, scratch, source, version, "Pair")
    leaves = [node for node in data["nodes"] if node["model"] is not None]
    rows = []
    for index, (node, target) in enumerate(zip(leaves, "XZ", strict=True)):
        mesh = models[node["model"]]
        measure(mesh, index, SCALES[kind])
        rows.append(dict(nodeId=node["id"], target=target, model=node["model"]))
    inspect_exchange(send, path, data)
    return rows, inspect_layout(send, path, rows, manifest_pin=summary["manifestSha256"])


def local_args(args, rows):
    placements = [dict(nodeId=r["nodeId"], matrixRowMajor=IDENTITY) for r in reversed(rows)]
    result = dict(args, basePoses=dict(frame="Base", units="mm", placements=placements))
    if len(rows) == 4:
        result["fixedNodeIds"] = [r["nodeId"] for r in rows]
    return result


def stale(send, args, rows):
    call(send, INSPECT, args, "LAYOUT_MANIFEST_MISMATCH")
    call(send, LOCALIZE, local_args(args, rows), "LAYOUT_MANIFEST_MISMATCH")


def reviewed(send, args, rows, *, reader=True):
    report = call(send, INSPECT, args)
    status = "ok" if reader else "READER_UNAVAILABLE"
    if (report["units"] != "mm" or not report["millimetresDeclared"] or report["diagnostics"]
            or report["assemblyComplete"] is not reader or report["geometryChecked"] is not reader
            or report["chChecked"] or report["kinematicsChecked"]
            or report["assignments"] != [dict(r, status=status) for r in rows]):
        raise ValueError(f"Unexpected reviewed inspection: {report['assignments']}")
    local = call(send, LOCALIZE, local_args(args, rows))
    expected = []
    for row in rows:
        matrix = IDENTITY.copy()
        if row["target"] == "Z":
            matrix[11] = -400
        expected.append(dict(nodeId=row["nodeId"], matrixRowMajor=matrix))
    if (local["geometryChecked"] or local["kinematicsChecked"] or local["diagnostics"]
            or local["poses"] != dict(units="mm", placements=expected)):
        raise ValueError("Incorrect localization of reviewed copy")


def verify(server, root, version):
    work, scratch, output = (root / key for key in ("inputs", "server", "reviewed"))
    for folder in (work, scratch, output):
        folder.mkdir(parents=True)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {unit: step_assembly(unit) for unit in PINS}
    sources.update(CD=step_assembly(nested=True), DC=step_assembly(nested=True, reverse_root=True))
    originals, plans, receipts = {}, {}, {}
    with stdio_session(server, installation, work, scratch) as send:
        session = Session(scratch, output)
        for kind, source in sources.items():
            step = work / f"{kind}.step"
            step.write_bytes(source)
            summary = import_step(send, step, digest(source))
            session.register(summary)
            receipts[kind] = summary
            path = Path(summary["manifestPath"])
            originals[path.parent] = snapshot(path.parent)

        for kind, summary in receipts.items():
            source = sources[kind]
            rows, args = controls(send, version, kind, summary, scratch, source)
            old = Path(args["path"])
            pin = summary["manifestSha256"]
            # The only simulated tool. All inspection, import and pose calls use actual stdio.
            result = session.confirm(str(old), pin, "mm")
            path = Path(result["manifestPath"])
            raw = path.read_bytes()
            new_pin = digest(raw)
            compare(dict(sourceSha256=digest(source), inputManifestSha256=pin, manifestPath=str(path),
                         manifestSha256=new_pin, units="mm", temporary=True), result)
            if (path.parent.parent != output or new_pin == pin
                    or json.loads(raw) != dict(json.loads(old.read_bytes()), units="mm")
                    or snapshot(path.parent) != {**originals[old.parent], old.name: new_pin}):
                raise ValueError("Unexpected confirmation copy")
            updated = dict(path=str(path), layout=dict(args["layout"], manifestSha256=new_pin))
            stale(send, dict(args, path=str(path)), rows)
            stale(send, dict(updated, path=str(old)), rows)
            reviewed(send, updated, rows)
            call(send, LOCALIZE, local_args(args, rows), "POSE_UNITS")
            plans[kind] = updated, rows

        for first, second in (("CD", "DC"), ("DC", "CD")):
            args, rows = plans[first]
            stale(send, dict(args, path=plans[second][0]["path"]), rows)
        if (len(originals) != 5 or len(list(output.iterdir())) != 5
                or any(snapshot(folder) != before for folder, before in originals.items())
                or any((work / f"{key}.step").read_bytes() != source for key, source in sources.items())):
            raise ValueError("Source changed or output reused")
    if any(folder.exists() for folder in originals):
        raise ValueError("Unmodified server imports not cleaned up")
    # The outer TemporaryDirectory owns the Python copies, independently of server lifetime.
    with stdio_session(server, root / "no-installation", work, scratch) as send:
        for args, rows in plans.values():
            reviewed(send, args, rows, reader=False)
    with stdio_session(server, installation, work, scratch) as send:
        for args, rows in plans.values():
            reviewed(send, args, rows)
    print(version, "5 Python confirmations, 14 identical OSD copies, 24 stale pin rejections, 5 copies after EOF")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS)
    options = parser.parse_args()
    with TemporaryDirectory(prefix="mm-step-confirm-") as temp:
        for selected in (options.version,) if options.version else VERSIONS:
            verify(options.server.resolve(strict=True), Path(temp).resolve() / selected, selected)
