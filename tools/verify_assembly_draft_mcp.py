"""Run confirmed STEP to Z/YX drafts without editing a manifest or supplying local poses."""
import argparse
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch

from step_confirmation import digest
from step_pair import step_assembly
from verify_base_points import saved_points
from verify_fixed_plan import plan_images
from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load
from verify_milling_file_sessions import verify_points
from verify_milling_files import verify_inventory
from verify_milling_files_mcp import check
from verify_milling_worker import IDENTITY, check_image, split_pose
from verify_nested_layout import prepare
from verify_pair_draft_geometry import pair_geometry
from verify_reference_draft import verify_output
from verify_reference_layout import localize
from verify_reference_points import add, sub
from verify_step_confirmation import controls, reviewed
from verify_step_confirmation_mcp import confirm
from verify_step_csharp_transfer import inspect_copy
from verify_step_fixed_pin import call, compare_orders
from verify_step_geometry_mcp import expected_geometry, inspect
from verify_step_import_mcp import import_step, stdio_session, verify_fixture
from verify_step_mcp_units import PINS
from verify_step_nested import identify
from verify_step_units import SCALES


CREATE = "create_milling_draft_from_assembly"


def nested(send, root, scratch, sample):
    # Exercise optional arguments independently of the STEP profiles.
    manifest, _, raw = prepare(root / "nested")
    job = load(EXAMPLE / "nested-job.json")
    assembly = load(EXAMPLE / "reference-nested.json")["assemblyPoses"]
    bmp = (EXAMPLE / "card-selective20/Preview.bmp").read_bytes()
    (manifest.parent / "Preview.bmp").write_bytes(bmp)
    before = snapshot(manifest.parent)
    args = dict(path=str(manifest), layout=dict(job["layout"], manifestSha256=digest(manifest.read_bytes())),
                assemblyPoses=assembly, referencePoints=sample["referencePoints"], fixedNodeIds=job["fixedNodeIds"],
                allowEmptyAxes=["X"], card=dict(image="Preview.bmp", sha256=digest(bmp)))
    call(send, CREATE, dict(args, card=None), "CARD_FORMAT")
    call(send, CREATE, dict(args, allowEmptyAxes=[]), "MILLING_INPUT_REJECTED")
    expected = localize(job["expected"], args["referencePoints"], assembly)
    report = call(send, "check_milling_export", dict(args, poses=expected))
    draft = call(send, CREATE, args)
    verify_output(scratch, draft, sample, report["assignments"], raw, assembly, bmp)
    verify_inventory(draft, [a["image"] for a in report["assignments"]], True)
    if snapshot(manifest.parent) != before:
        raise ValueError("Nested input changed")


def check_copy(send, folder, version, kind, saved, sample):
    if kind not in PINS:
        return inspect_copy(send, saved, folder, version)
    check(send, folder, saved["saved"], dict(matches=True, missing=[], changed=[], extra=[]))
    verify_points(send, folder, saved)
    count = pair_geometry(folder / saved["xml"], kind, sample)
    if count != {"19": 72, "20": 312}[version]:
        raise ValueError(f"Unexpected Pair coordinate count: {count}")
    return count


def check_peer_dc(send, receipt, case, models):
    # Independent Twin DC centimetre export by @anzory, Research #1 comment 7703537210.
    rows = expected_geometry(receipt, dict(nodes=case.nodes), models, "20", "DC", 10)
    inspect(send, dict(path=receipt["manifestPath"], manifestSha256=receipt["manifestSha256"]), rows)
    ca = rows["occurrences"][2]
    if (len(case.nodes) != 14 or ca["min"] != [1110, -280, 580] or ca["max"] != [1160, -210, 690]
            or ca["extent"] != [50, 70, 110] or len(ca["points"]) != 10
            or (ca["surfaceVertices"], ca["lineVertices"]) != (24, 28)):
        raise ValueError("Twin DC centimetre geometry differs from peer controls")


def check_peer_draft(folder, saved, models):
    if saved["axis"] != [-160, 150, -415]:
        raise ValueError("Unexpected AxisY offset")
    count = 0
    for data in models.values():
        label, _, _ = identify(data, 10)
        local = saved_points((folder / saved["images"][label]).read_bytes(), [])
        offset = saved["axis"] if label.startswith("C") else (0, 0, 0)
        base = [add(p, offset) for p in local]
        direct = [sub(p, saved["ref"]["spindleFace"]) for p in saved_points(data, [])]
        if base != direct:
            raise ValueError(f"Twin DC {label}: axis chain and direct coordinates disagree")
        count += 3 * len(base)
        if label == "CA" and ((1145, -370, 515) not in local
                              or not {(985, -220, 100), (1035, -220, 100)}.issubset(base)):
            raise ValueError("Twin DC control edge differs from peer coordinates")
    if count != 624:
        raise ValueError("Incomplete Twin DC comparison")
    print("7703537210 Twin DC cm, CA local and Base edge, 624 Base coordinates verified")


def write(send, version, kind, unit, source, root, scratch, sample, allocated):
    step = root / f"{kind}-{unit}.step"
    with step.open("xb") as stream:
        stream.write(source)
    if kind not in PINS:
        other = step_assembly(unit, nested=True, reverse_root=kind == "CD")
        call(send, "import_step_assembly", dict(path=str(step), sourceSha256=digest(other)), "STEP_DIGEST_MISMATCH")
    receipt = import_step(send, step, digest(source))
    original = Path(receipt["manifestPath"])
    allocated.add(original.parent)
    before = snapshot(original.parent)
    peer_models = None
    if kind in PINS:
        rows, args = controls(send, version, kind, receipt, scratch, source)
    else:
        case, args = verify_fixture(send, receipt, scratch, source, version, kind, twin_scale=SCALES[unit])
        rows = case.rows
        if (version, kind, unit, sample["comment"]) == ("20", "DC", "cm", "7696838427"):
            peer_models = {row["model"]: (original.parent / row["model"]).read_bytes() for row in rows}
            check_peer_dc(send, receipt, case, peer_models)
    path, pin = confirm(send, receipt, before, scratch, allocated)
    updated = dict(path=str(path), layout=dict(args["layout"], manifestSha256=pin))
    reviewed(send, updated, rows)
    preview = call(send, "preview_machine_layout", updated)
    fixed = [] if kind in PINS else [r["nodeId"] for r in reversed(rows)]
    routes = plan_images(preview, fixed)
    assembly = dict(frame="assembly-zero", units="mm",
                    placements=[dict(nodeId=r["nodeId"], matrixRowMajor=IDENTITY) for r in reversed(rows)])
    request = dict(updated, referencePoints=sample["referencePoints"], assemblyPoses=assembly)
    if fixed:
        request["fixedNodeIds"] = fixed
    before_rejection = snapshot(scratch)
    call(send, CREATE, dict(request, **args), "POSE_UNITS")
    call(send, CREATE, dict(request, layout=args["layout"]), "LAYOUT_MANIFEST_MISMATCH")
    unpinned = {k: v for k, v in updated["layout"].items() if k != "manifestSha256"}
    call(send, CREATE, dict(request, layout=unpinned), "LAYOUT_PIN_REQUIRED")
    if snapshot(scratch) != before_rejection:
        raise ValueError("Invalid input left output")

    draft = call(send, CREATE, request)
    xml = Path(draft["xml"]).resolve(strict=True)
    if (xml.parent.parent.parent != scratch or xml.stem != draft["id"] or draft["imageCount"] != len(rows)
            or not draft["readBack"] or not draft["temporary"]
            or any(draft[k] for k in ("editorVerified", "camVerified", "motionChecked", "chChecked"))):
        raise ValueError("Unexpected draft or verification claims")
    verify_inventory(draft, [r["image"] for r in routes], False)
    poses = localize(routes, sample["referencePoints"], assembly)
    images = {}
    for row, route, pose in zip(rows, routes, poses["placements"], strict=True):
        raw = (path.parent / row["model"]).read_bytes()
        out = (xml.parent / route["image"]).read_bytes()
        if (row["nodeId"] != route["nodeId"] or row["target"] != route["target"]
                or not check_image(out, split_pose(raw)[0], pose["matrixRowMajor"])):
            raise ValueError("Changed OSD payload, missing matrix or incorrect binding")
        if fixed:
            label, _, _ = identify(raw, SCALES[unit])
            images[label] = route["image"]
    saved = dict(xml=xml.name, ref=sample["referencePoints"], axis=sample["workpieceBase"], images=images,
                 saved=draft["inventory"], hashes=snapshot(xml.parent))
    if fixed:
        saved["twinScale"] = SCALES[unit]
    if peer_models is not None:
        check_peer_draft(xml.parent, saved, peer_models)
    if (snapshot(original.parent) != before or snapshot(path.parent) != {**before, path.name: pin}
            or step.read_bytes() != source):
        raise ValueError("STEP or server package changed")
    return xml.parent, saved


def verify(server, installation, cam, version, dest, sample):
    sources = {(unit, unit): step_assembly(unit) for unit in PINS}
    for unit in SCALES:
        for order in ("CD", "DC"):
            sources[order, unit] = step_assembly(unit, nested=True, reverse_root=order == "DC")
    saved, expected, allocated = {}, {}, set()
    with TemporaryDirectory(prefix="mm-step-write-") as temp:
        root = Path(temp).resolve()
        scratch = root / "writer"
        scratch.mkdir()
        with patch.dict(os.environ, MM_CAM_EXE=str(cam)), stdio_session(server, installation, root, scratch) as send:
            schema, = [t["inputSchema"] for t in send("tools/list", {})["tools"] if t["name"] == CREATE]
            required = {"path", "layout", "referencePoints", "assemblyPoses"}
            optional = {"allowEmptyAxes", "fixedNodeIds", "card", "collisionPairs"}
            if set(schema["required"]) != required or set(schema["properties"]) != required | optional:
                raise ValueError("Unexpected assembly draft schema")
            for key, source in sources.items():
                kind, unit = key
                folder, saved[key] = write(send, version, kind, unit, source, root, scratch, sample, allocated)
                expected[key] = check_copy(send, folder, version, kind, saved[key], sample)
                copytree(folder, dest / "-".join(key))
            nested(send, root, scratch, sample)
        if len(allocated) != 2 * len(sources) or any(p.exists() for p in allocated):
            raise ValueError("Temporary STEP packages survived EOF")
    if root.exists():
        raise ValueError("Writer workspace still present")
    before = snapshot(dest)
    with TemporaryDirectory(prefix="mm-step-read-") as temp:
        reader = Path(temp).resolve()
        with patch.dict(os.environ, MM_CAM_EXE=str(reader / "absent.exe")), \
                stdio_session(server, reader / "absent", reader, reader) as send:
            for key in sources:
                if check_copy(send, dest / "-".join(key), version, key[0], saved[key], sample) != expected[key]:
                    raise ValueError("Relocation changed geometry")
    if snapshot(dest) != before:
        raise ValueError("Changed draft during inspection")
    for unit, scale in SCALES.items():
        cd, dc = expected["CD", unit], expected["DC", unit]
        error = compare_orders(cd, dc)
        # Scale the geometry in assembly coordinates. The spindle face stays in mm.
        face = sample["referencePoints"]["spindleFace"]
        count = 0
        for label, (_, points) in cd.items():
            baseline = expected["CD", "mm"][label][1]
            for actual, reference in zip(points, baseline, strict=True):
                for x, x0, origin in zip(actual, reference, face, strict=True):
                    if abs(x - ((x0 + origin) * scale - origin)) > 1e-8:
                        raise ValueError(f"Incorrect Base scaling for {unit} {label}")
                    count += 1
        print(version, unit, count, "Twin coordinates per order, CD/DC max error", error, "mm")
    print(version, len(sources), "relocated drafts and empty X with card verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--version", required=True, choices=["19", "20"])
    opts = parser.parse_args()
    sample, = [s for s in load(EXAMPLE / "reference-points.json") if s["comment"] == "7696838427"]
    with TemporaryDirectory(prefix="mm-drafts-") as temp:
        verify(opts.server.resolve(strict=True), opts.installation.resolve(strict=True), opts.cam.resolve(strict=True),
               opts.version, Path(temp).resolve(), sample)
