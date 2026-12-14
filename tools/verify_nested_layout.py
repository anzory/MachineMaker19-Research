"""Exercise the entire static MM-09 chain on the shared nested assembly."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copytree
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import HEAD, OLD, SLIDE, TOLERANCE, compare_points, tetrahedron
from verify_fixed_images import check_xml
from verify_layout import EXAMPLE, load, stdio_session
from verify_line_blocks import HEADER
from verify_milling_worker import check_image, split_pose


POINTS = {"images/head.osd": HEAD, "images/slide.osd": SLIDE}
EMPTY = "images/empty.osd"


def prepare(folder):
    folder.mkdir()
    (folder / "images").mkdir()
    manifest = folder / "nested.mm.json"
    manifest.write_bytes((EXAMPLE / manifest.name).read_bytes())
    doc = load(manifest)
    raw = {p: tetrahedron(vertices) for p, vertices in POINTS.items()}
    raw[EMPTY] = HEADER + bytes([5, 0]) + struct.pack("<B16d", 7, *(OLD[4*r+c] for c in range(4) for r in range(4)))
    for model in doc["models"]:
        key = model["path"]
        if sha256(raw[key]).hexdigest() != model["sha256"]:
            raise ValueError(f"Synthetic fixture digest mismatch for {key}")
        (folder / key).write_bytes(raw[key])
    return manifest, doc, raw


def verify(server, installation, cam_exe, keep=None):
    if keep is not None and keep.exists():
        raise ValueError("A new destination is required")
    job = load(EXAMPLE / "nested-job.json")
    expected = job["expected"]
    world = {a["nodeId"]: a["matrixRowMajor"] for a in job["basePoses"]["placements"]}
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        manifest, doc, raw = prepare(root / "Сборка")
        originals = {p: p.read_bytes() for p in manifest.parent.rglob("*") if p.is_file()}
        nodes = [node for node in doc["nodes"] if node["model"] is not None]
        assignments, local = [], []
        for n, route in zip(nodes, expected, strict=True):
            if n["id"] != route["nodeId"]:
                raise ValueError("Expected order differs from manifest")
            assignments.append(dict(nodeId=n["id"], target=route["target"], model=n["model"]))
            matrix = world[n["id"]].copy()
            matrix[11] = route["localZ"]
            local.append(dict(nodeId=n["id"], matrixRowMajor=matrix))
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=120) as send:
            def call(name, **options):
                args = dict(path=str(manifest), layout=job["layout"], **options)
                reply = send("tools/call", dict(name=name, arguments=args))
                text = reply["content"][0]["text"]
                if reply.get("isError"):
                    raise ValueError(text[:160])
                return json.loads(text)

            preview = call("preview_machine_layout")
            if (preview["nodes"] != job["layout"]["nodes"] or preview["assignments"] != assignments
                    or preview["geometryChecked"] or preview["diagnostics"]):
                raise ValueError("Unexpected layout")
            inspection = call("inspect_machine_layout")
            inspected = [dict(a, status="OSD_NO_PRIMITIVES" if a["model"] == EMPTY else "ok") for a in assignments]
            if (inspection["assignments"] != inspected or inspection["assemblyComplete"]
                    or inspection["geometryChecked"] or not inspection["millimetresDeclared"]
                    or inspection["diagnostics"] or len(inspection["models"]) != 3):
                raise ValueError("Unexpected geometry inspection")
            for m, result in zip(doc["models"], inspection["models"], strict=True):
                if m["path"] != result["path"]:
                    raise ValueError("Model order changed")
                if m["path"] == EMPTY:
                    if result["status"] != "OSD_NO_PRIMITIVES" or result["mesh"] is not None:
                        raise ValueError("Unexpected empty stream")
                elif result["mesh"]["matrixRowMajor"] != list(OLD) or result["mesh"]["vertices"] != 12:
                    raise ValueError("Incorrect source geometry")
            fixed = job["fixedNodeIds"]
            poses = call("localize_milling_poses", basePoses=job["basePoses"], fixedNodeIds=fixed)["poses"]
            if poses != dict(units="mm", placements=local):
                raise ValueError("Unexpected localization")
            placed = call("preview_machine_placements", poses=poses)
            if placed["assignments"] != [dict(a, **p) for a, p in zip(assignments, local, strict=True)]:
                raise ValueError("Incorrect assignment or pose")
            options = dict(poses=poses, fixedNodeIds=fixed, allowEmptyAxes=job["allowEmptyAxes"])
            check = call("check_milling_export", **options)
            if not check["inputsAccepted"] or check["blockers"]:
                raise ValueError(check["blockers"])
            for p, route, row in zip(placed["assignments"], expected, check["assignments"], strict=True):
                status = "EMPTY_AXIS" if p["model"] == EMPTY else "ok"
                if row != dict(p, fixedId=route["fixedId"], image=route["image"], status=status,
                               sha256=sha256(raw[p["model"]]).hexdigest(), ch="not_requested"):
                    raise ValueError("Unexpected export plan")
            draft = call("create_milling_draft", **options)

        xml = Path(draft["xml"]).resolve(strict=True)
        if (xml.parent.parent.parent != root or xml.stem != draft["id"] or not draft["readBack"]
                or draft["imageCount"] != 8 or any(draft[k] for k in ("camVerified", "motionChecked", "chChecked"))):
            raise ValueError("Unexpected draft")
        machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
        if machine.get("ID") != xml.stem or machine.find("GUID").get("DefaultValue") != draft["guid"]:
            raise ValueError("Draft identity")
        children = [a["fixedId"] for a in expected if a["fixedId"]]
        chains = check_xml(machine, children, {"Base", "X", "Y"})
        if chains != {"Base": [], "X": [], "Y": [], "Z": [400]}:
            raise ValueError("Unexpected static transformations")
        if set((xml.parent / "Images").iterdir()) != {xml.parent / a["image"] for a in expected}:
            raise ValueError("Image set")
        error = 0
        for route, row in zip(expected, check["assignments"], strict=True):
            saved = (xml.parent / route["image"]).read_bytes()
            key = row["model"]
            if not check_image(saved, split_pose(raw[key])[0], row["matrixRowMajor"]):
                raise ValueError("Expected explicit Matrix")
            if key == EMPTY:
                if route["firstInBase"] is not None:
                    raise ValueError("No control vertex for an empty axis")
                continue
            delta, first = compare_points(saved, chains[row["target"]], "Base", POINTS[key], world[row["nodeId"]])
            if not all(abs(a-b) <= TOLERANCE for a, b in zip(first, route["firstInBase"], strict=True)):
                raise ValueError(f"Incorrect Base point for {row['nodeId']}")
            error = max(error, delta)
        if any(p.read_bytes() != value for p, value in originals.items()):
            raise ValueError("Source changed")
        if keep is not None:
            keep.mkdir()
            for source, name in ((manifest.parent, "input"), (xml.parent, "draft")):
                dest = copytree(source, keep / name)
                for p in source.rglob("*"):
                    if p.is_file() and (dest / p.relative_to(source)).read_bytes() != p.read_bytes():
                        raise ValueError("Retained copy changed")
            (keep / "nested-job.json").write_bytes((EXAMPLE / "nested-job.json").read_bytes())
            print("Local copy:", keep / "draft" / xml.name)
        print(f"Nested: 6 calls, 8 images, 5 fixed, 1 empty, 252 coordinates, max error {error:.3g}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--keep", type=Path, help="Retain synthetic input and verified draft in a new directory")
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)), keep=args.keep)
