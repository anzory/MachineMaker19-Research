"""Exercise Twin through separate MCP import, Z/YX writing and relocated verification sessions."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch

from step_pair import step_assembly
from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load
from verify_step_csharp_transfer import inspect_copy, read_control
from verify_step_fixed_pin import call, compare_orders
from verify_step_import_mcp import import_step, stdio_session, verify_fixture
from verify_step_reference import inspect, plan, review


ORDERS = ("CD", "DC")


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, allow_nan=False)


def import_session(server, installation, version, exports):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        scratch = root / "temp"
        scratch.mkdir()
        original = {}
        with stdio_session(server, installation, root, scratch) as send:
            for order in ORDERS:
                data = step_assembly(nested=True, reverse_root=order == "DC")
                path = root / (order + ".step")
                path.write_bytes(data)
                result = import_step(send, path, sha256(data).hexdigest())
                case, _ = verify_fixture(send, result, scratch, data, version, order)
                original[order] = case.manifest.parent
                copy = copytree(case.manifest.parent, exports / order)
                if snapshot(copy) != snapshot(case.manifest.parent) or path.read_bytes() != data:
                    raise ValueError("Incomplete export copy or modified STEP")
                save(exports / (order + ".json"), result)
        if any(folder.exists() for folder in original.values()):
            raise ValueError("Import package still present after EOF")
    if root.exists():
        raise ValueError("Import session still accessible")


def prepare(send, exports, version, order, sample):
    summary = load(exports / (order + ".json"))
    copy = exports / order / Path(summary["manifestPath"]).name
    # Retain the original pin when relocating. Re-identify every part from the copied vertices.
    moved = dict(summary, manifestPath=str(copy))
    source = step_assembly(nested=True, reverse_root=order == "DC")
    case, _ = verify_fixture(send, moved, exports, source, version, order)
    args, routes = review(send, case, sample["referencePoints"])
    confirmed = Path(args["path"])
    if (load(confirmed) != dict(load(copy), units="mm")
            or args["layout"]["manifestSha256"] == summary["manifestSha256"]):
        raise ValueError("Review did not isolate the units change")
    return case, plan(send, args, routes, sample, case), routes


def write_session(server, installation, cam, version, dest, sample):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        exports = root / "copies"
        exports.mkdir()
        import_session(server, installation, version, exports)
        original = snapshot(exports)
        scratch = root / "writer"
        scratch.mkdir()
        with patch.dict(os.environ, MM_CAM_EXE=str(cam)), stdio_session(server, installation, root, scratch) as send:
            plans = [prepare(send, exports, version, order, sample) for order in ORDERS]
            reviewed = snapshot(exports)
            if (set(reviewed) - set(original) != {order + "/reviewed.mm.json" for order in ORDERS}
                    or any(reviewed.get(key) != value for key, value in original.items())):
                raise ValueError("Unexpected change to the imported package")
            # Refuse the unknown-units pin on the reviewed manifest and the other order's entire plan.
            before = snapshot(scratch)
            for (case, job, _), (_, other, _) in zip(plans, reversed(plans), strict=True):
                prior = dict(job, layout=dict(job["layout"], manifestSha256=case.digest))
                for bad in (prior, dict(job, path=other["path"])):
                    for tool in ("check_milling_export", "create_milling_draft"):
                        call(send, tool, bad, "LAYOUT_MANIFEST_MISMATCH")
            if snapshot(scratch) != before or list(scratch.rglob("*.xml")):
                raise ValueError("Rejected plan left output")
            outputs = set()
            points = {}
            for order, (case, job, routes) in zip(ORDERS, plans, strict=True):
                draft = call(send, "create_milling_draft", job)
                xml, points[order] = inspect(send, scratch, draft, case, job, routes, sample)
                outputs.add(xml)
                copytree(xml.parent, dest / order)
                save(dest / (order + ".json"), dict(inventory=draft["inventory"], xml=xml.name,
                     images={case.labels[r["nodeId"]]: r["image"] for r in routes}))
            if len(outputs) != 2 or set(scratch.rglob("MM_*.xml")) != outputs or snapshot(exports) != reviewed:
                raise ValueError("Writer changed the input or produced unexpected output")
    if root.exists():
        raise ValueError("Writer files still available")
    return points


def verify(server, installation, cam, version, sample):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        dest = root / "Перенос"
        dest.mkdir()
        expected = write_session(server, installation, cam, version, dest, sample)
        before = snapshot(dest)
        scratch = root / "reader"
        scratch.mkdir()
        points = []
        # The third session receives no installation. Only saved file lists, references and copies remain.
        with patch.dict(os.environ, MM_CAM_EXE=str(root / "absent.exe")), \
                stdio_session(server, root / "absent", root, scratch) as send:
            for order in ORDERS:
                control = read_control(dest, order, sample)
                placed = inspect_copy(send, control, control["folder"], version)
                if placed != expected[order]:
                    raise ValueError("Moved draft changed Fixed identifiers or Base coordinates")
                points.append(placed)
        if snapshot(dest) != before:
            raise ValueError("Read-only verification modified the transferred drafts")
        print(version, "3 sessions, 2 drafts, 8 stale calls rejected, CD/DC max difference",
              compare_orders(*points), "mm")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    for v in ("19", "20"):
        for key in ("installation", "cam"):
            parser.add_argument(key + v, type=Path)
    args = parser.parse_args()
    sample, = [s for s in load(EXAMPLE / "reference-points.json") if s["comment"] == "7696838427"]
    for v in ("19", "20"):
        verify(args.server.resolve(strict=True), getattr(args, "installation" + v).resolve(strict=True),
               getattr(args, "cam" + v).resolve(strict=True), v, sample)
