"""Exercise synthetic line primitives on a single milling axis over MCP stdio."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_layout import EXAMPLE, compare, load, stdio_session
from verify_milling_files import verify_inventory
from verify_milling_worker import IDENTITY, check_image, check_template


def line_sample(mode, count):
    if mode not in (1, 2, 3) or count not in range(5):
        raise ValueError("Unsupported line sample")
    title = b"OpenGL stream file (version 2.00)"
    header = struct.pack("<101pi", title, 2)
    points = [(1, 2, 3), (6.25, -4, 8), (2, 5, 0), (2, 5, 7)]
    vertices = b"".join(struct.pack("<B3f", 3, *p) for p in points[:count])
    snap = struct.pack("<B6d", 8, 1, 2, 3, 0, 1, 0)
    return header + struct.pack("<Bi", 0, mode) + vertices + b"\x01" + snap


def verify(server, installation, cam_exe, blocks=False):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        manifest = root / "case.mm.json"
        doc = load(EXAMPLE / "example.mm.json")
        doc["diagnostics"] = []
        doc["nodes"][2]["model"] = doc["nodes"][4]["model"] = None
        doc["models"] = doc["models"][:1]
        model, = doc["models"]
        image = root / model["path"]
        image.parent.mkdir()
        job = dict(path=str(manifest), layout=load(EXAMPLE / "layout.json"), poses=load(EXAMPLE / "poses.json"))
        job["layout"]["bindings"] = [dict(nodeId="/Items/1", target="Y")]
        pose = job["poses"]["placements"][1]
        job["poses"]["placements"] = [pose]
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)

        def call(name, args, expected_error=None):
            reply = send("tools/call", dict(name=name, arguments=args))
            text = reply["content"][0]["text"]
            if expected_error and reply.get("isError") and text.rsplit(": ", 1)[-1] == expected_error:
                return
            if reply.get("isError") or expected_error:
                raise ValueError(f"{name} expected {expected_error}, got {text[:160]}")
            return json.loads(text)

        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=100) as send:
            if blocks:
                from scan_line_blocks import analyze
                from verify_line_blocks import HEADER, SNAP, samples
                cases = [(HEADER + SNAP, 0)] + [(s, analyze(s)["blocks"]) for s in samples().values()]
            else:
                cases = [(line_sample(mode, count), 1) for mode in (1, 2, 3) for count in range(5)]
            for data, lines in cases:
                image.write_bytes(data)
                model["sha256"] = sha256(data).hexdigest()
                original = json.dumps(doc).encode()
                manifest.write_bytes(original)
                before = set(root.iterdir())
                strict = call("check_milling_export", job)
                allowed = dict(job, allowEmptyAxes=["Y"])
                report = call("check_milling_export", allowed)
                if not lines:
                    # Code 9 alone has no Begin/End and is outside the metadata-only allowlist.
                    for request, reply in ((job, strict), (allowed, report)):
                        if (reply["inputsAccepted"] or reply["blockers"] != ["MODEL_UNAVAILABLE"]
                                or reply["assignments"][0]["status"] != "OSD_INVALID"):
                            raise ValueError("Unexpected snap-only result")
                        call("create_milling_draft", request, "MILLING_INPUT_REJECTED")
                    if set(root.iterdir()) != before or image.read_bytes() != data or manifest.read_bytes() != original:
                        raise ValueError("Snap-only refusal modified inputs or left a draft")
                    continue
                info = call("inspect_osd", dict(path=str(image)))
                inspected = dict(version=2, vertices=0, normals=0, groups=0, lines=lines, snaps=1)
                compare(dict(inspected, matrixRowMajor=IDENTITY), info)
                row = dict(**pose, model=model["path"], target="Y", image="Images/Y.osd",
                           sha256=model["sha256"], ch="not_requested")
                common = dict(schema="mm.milling-export-check/1", template="MillMachine_3d_Z_Tool_YX_Workpiece",
                              units="mm", nodes=job["layout"]["nodes"], diagnostics=[],
                              chChecked=False, kinematicsChecked=False)
                compare(dict(common, inputsAccepted=False, blockers=["EMPTY_MESH"],
                             assignments=[dict(row, status="ok")]), strict)
                compare(dict(common, inputsAccepted=True, blockers=[],
                             assignments=[dict(row, status="EMPTY_AXIS")]), report)
                call("create_milling_draft", job, "MILLING_INPUT_REJECTED")
                if set(root.iterdir()) != before:
                    raise ValueError("Unexpected output before opt-in")
                result = call("create_milling_draft", allowed)
                xml = Path(result["xml"]).resolve(strict=True)
                if (xml.parent.parent.parent != root or set(root.iterdir()) - before != {xml.parent.parent}
                        or result["imageCount"] != 1 or not result["readBack"]
                        or any(result[k] for k in ("camVerified", "motionChecked", "chChecked"))):
                    raise ValueError("Unexpected draft")
                verify_inventory(result, ["Images/Y.osd"], False)
                machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
                if (xml.stem != result["id"] or machine.get("ID") != result["id"]
                        or machine.find("GUID").get("DefaultValue") != result["guid"]):
                    raise ValueError("Unexpected machine identity")
                check_template(machine, {"Y"})
                saved, = (xml.parent / "Images").iterdir()
                matrix = pose["matrixRowMajor"]
                if saved.name != "Y.osd" or not check_image(saved.read_bytes(), data, matrix):
                    raise ValueError("Missing axis image or matrix")
                compare(dict(inspected, matrixRowMajor=matrix), call("inspect_osd", dict(path=str(saved))))
                if image.read_bytes() != data or manifest.read_bytes() != original:
                    raise ValueError("Inputs changed")
    drafts = sum(lines > 0 for _, lines in cases)
    print(f"MM-09 line axes passed: {len(cases)} synthetic streams, {2*len(cases)} reports, "
          f"{2*len(cases)-drafts} rejections and {drafts} drafts")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--blocks", action="store_true", help="Check mixed blocks and line snaps")
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in (args.server, args.installation, args.cam_exe)), blocks=args.blocks)
