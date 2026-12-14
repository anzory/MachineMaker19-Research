"""Verify intentionally empty milling axes through MCP using private copies only."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_layout import EXAMPLE, load, stdio_session
from verify_milling_worker import check_image, check_template, keep_checked_pair, split_pose


def verify(server, installation, cam_exe, keep_drafts=None):
    if keep_drafts is not None and keep_drafts.exists():
        raise ValueError("Keeping empty-axis drafts requires a new directory")
    base = installation.parent / "Machines/Schemas"
    mesh = (base / "Abstract/Images/LowerEDMHead.osd").read_bytes()
    empty = (base / "Milling/5-axis (AB)/Mira2/Images/AxisY.osd").read_bytes()
    lines = empty[:105] + b"".join(struct.pack("<BiB", 0, mode, 1) for mode in (1, 2, 3))
    duplicate = empty + struct.pack("<B16d", 7, *(int(i % 5 == 0) for i in range(16)))
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        manifest = root / "case.mm.json"
        doc = load(EXAMPLE / "example.mm.json")
        doc["diagnostics"] = []
        (root / "images").mkdir()
        job = dict(path=str(manifest), layout=load(EXAMPLE / "layout.json"), poses=load(EXAMPLE / "poses.json"))
        env = dict(os.environ, MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)

        def prepare(slide, head):
            for m, data in zip(doc["models"], [slide, head], strict=True):
                (root / m["path"]).write_bytes(data)
                m["sha256"] = sha256(data).hexdigest()
            manifest.write_text(json.dumps(doc), encoding="utf-8")

        def call(name, axes=None, error=None):
            args = dict(job) if axes is None else dict(job, allowEmptyAxes=axes)
            reply = send("tools/call", dict(name=name, arguments=args))
            text = reply["content"][0]["text"]
            if error:
                if not reply.get("isError") or text.rsplit(": ", 1)[-1] != error:
                    raise ValueError(f"{name} expected {error}, got {text[:160]}")
                return
            if reply.get("isError"):
                raise ValueError(text[:160])
            return json.loads(text)

        def check(axes, statuses, blockers):
            before = set(root.iterdir())
            originals = {p: p.read_bytes() for p in [manifest, *(root / "images").iterdir()]}
            report = call("check_milling_export", axes)
            rows = report["assignments"]
            if (report["blockers"] != blockers or report["inputsAccepted"] != (not blockers)
                    or [r["status"] for r in rows] != statuses or set(root.iterdir()) != before):
                raise ValueError((axes, report))
            result = call("create_milling_draft", axes, "MILLING_INPUT_REJECTED" if blockers else None)
            if blockers:
                if set(root.iterdir()) != before:
                    raise ValueError("Rejected job left a directory")
            else:
                xml = Path(result["xml"]).resolve(strict=True)
                targets = {b["nodeId"]: b["target"] for b in job["layout"]["bindings"]}
                poses = {p["nodeId"]: p["matrixRowMajor"] for p in job["poses"]["placements"]}
                models = {n["id"]: n["model"] for n in doc["nodes"] if n["model"] is not None}
                if [row["nodeId"] for row in rows] != list(models):
                    raise ValueError("Unexpected occurrence order")
                if (result["imageCount"] != len(targets) or not result["readBack"] or xml.parent.parent.parent != root
                        or set(root.iterdir()) - before != {xml.parent.parent}
                        or any(result[k] for k in ("camVerified", "motionChecked", "chChecked"))):
                    raise ValueError("Unexpected draft")
                machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
                if (xml.stem != result["id"] or machine.get("ID") != result["id"]
                        or machine.find("GUID").get("DefaultValue") != result["guid"]):
                    raise ValueError("Unexpected machine identity")
                check_template(machine, set(targets.values()))
                images = xml.parent / "Images"
                if {p.name for p in images.iterdir()} != {f"{t}.osd" for t in targets.values()}:
                    raise ValueError("Unexpected image files")
                for row in rows:
                    node = row["nodeId"]
                    if (row["target"] != targets[node] or row["matrixRowMajor"] != poses[node]
                            or row["model"] != models[node] or row["image"] != f"Images/{targets[node]}.osd"):
                        raise ValueError("Unexpected assignment or pose")
                    body, _, _ = split_pose(originals[root / row["model"]])
                    check_image((images / f"{targets[node]}.osd").read_bytes(), body, poses[node])
            if any(p.read_bytes() != data for p, data in originals.items()):
                raise ValueError("Inputs changed")
            return None if blockers else xml.parent

        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=100) as send:
            ok, blank, meta = "ok", "EMPTY_AXIS", "OSD_NO_PRIMITIVES"
            prepare(empty, mesh)
            check(None, [meta, meta, ok], ["EMPTY_MESH"])
            check(["X"], [blank, meta, ok], ["EMPTY_MESH"])
            mixed = check(["X", "Y"], [blank, blank, ok], [])
            # Research #1 comment 7693155126. A nonempty list validates every metadata stream.
            prepare(duplicate, empty)
            for axes in (None, []):
                check(axes, [meta, meta, meta], ["EMPTY_MESH"])
            check(["Z"], ["OSD_MULTIPLE_MATRICES", "OSD_MULTIPLE_MATRICES", blank], ["MODEL_UNAVAILABLE"])
            for invalid in (["x"], ["Y", "Y"], ["Base"]):
                call("check_milling_export", invalid, "EMPTY_AXIS_TARGET")
            prepare(mesh, lines)
            check(None, [ok, ok, ok], ["EMPTY_MESH"])
            check(["Z"], [ok, ok, blank], [])
            prepare(mesh, duplicate)
            check(None, [ok, ok, meta], ["EMPTY_MESH"])
            for bad, status in ((empty[:-1], "OSD_INVALID"), (b"", "OSD_INVALID"),
                                (duplicate, "OSD_MULTIPLE_MATRICES")):
                prepare(mesh, bad)
                check(["Z"], [ok, ok, status], ["MODEL_UNAVAILABLE"])
            prepare(mesh, empty)
            (root / "images/head.osd").write_bytes(lines)
            check(["Z"], [ok, ok, "OSD_DIGEST_MISMATCH"], ["MODEL_UNAVAILABLE"])
            prepare(mesh, empty)
            check(["Z"], [ok, ok, blank], [])
            # Y has no visible model. X and Z still exist but have no file assignment.
            doc["nodes"][2]["model"] = doc["nodes"][4]["model"] = None
            doc["models"] = doc["models"][:1]
            minimal = empty[:105] + bytes([5, 1, 5, 0])
            (root / "images/slide.osd").write_bytes(minimal)
            doc["models"][0]["sha256"] = sha256(minimal).hexdigest()
            manifest.write_text(json.dumps(doc), encoding="utf-8")
            job["layout"]["bindings"] = [dict(nodeId="/Items/1", target="Y")]
            pose = job["poses"]["placements"][1]
            job["poses"]["placements"] = [pose]
            call("check_milling_export", ["X"], "EMPTY_AXIS_TARGET")
            single = check(["Y"], [blank], [])
            if keep_drafts is not None:
                for xml in keep_checked_pair([mixed, single], keep_drafts):
                    print("Local draft:", xml)
    print("MM-09 empty axes passed: 4 drafts, 11 rejected drafts, 4 invalid target lists and recovery")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--keep-drafts", type=Path, metavar="NEW_DIR",
                        help="Keep the empty X/Y with visible Z and empty Y only drafts for local checks")
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in (args.server, args.installation, args.cam_exe)),
           keep_drafts=args.keep_drafts)
