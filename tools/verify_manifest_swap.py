"""Swap private synthetic inputs between milling preflight and draft creation."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import BASE, HEAD, SLIDE, TOLERANCE, compare_points
from verify_fixed_images import check_xml
from verify_layout import load, stdio_session
from verify_manifest_pin import FOLDER, KEY, MISMATCH, check_pin, images, samples
from verify_milling_worker import check_image, split_pose


LOCAL = {"X": list(BASE), "Z": [0, -1, 0, 10, 1, 0, 0, -20, 0, 0, 1, -370, 0, 0, 0, 1]}
FIRST = {"X": ((-4, 3, 11), (-8, -1, 14)), "Z": ((5, -23, 37), (8, -19, 33))}


def request(path, revised=False):
    layout = load(FOLDER / "layout.json")
    del layout[KEY]
    if revised:
        for b in layout["bindings"]:
            b["target"] = {"X": "Z", "Z": "X"}[b["target"]]
    poses = [dict(nodeId=b["nodeId"], matrixRowMajor=LOCAL[b["target"]]) for b in layout["bindings"]]
    return dict(path=str(path), layout=layout, poses=dict(units="mm", placements=poses))


def check_plan(plan, manifest, targets, invalid=False):
    if plan["inputsAccepted"] == invalid or plan["blockers"] != (["MODEL_UNAVAILABLE"] if invalid else []):
        raise ValueError(f"Unexpected preflight blockers: {plan['blockers']}")
    for i, (row, target, model) in enumerate(zip(plan["assignments"], targets, manifest["models"], strict=True)):
        expected = dict(nodeId=f"/Items/{i}", model=f"images/{i}.osd", target=target,
                        matrixRowMajor=LOCAL[target], image=f"Images/{target}.osd",
                        status="OSD_DIGEST_MISMATCH" if invalid else "ok",
                        sha256=model["sha256"], ch="not_requested")
        if row != expected:
            raise ValueError(f"Unexpected plan row {row}")


def read_draft(root, draft, swapped):
    xml = Path(draft["xml"]).resolve(strict=True)
    if (xml.parent.parent.parent != root or xml.stem != draft["id"] or not draft["readBack"]
            or draft["imageCount"] != 2 or any(draft[k] for k in ("camVerified", "motionChecked", "chChecked"))):
        raise ValueError("Unexpected draft")
    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    if machine.get("ID") != xml.stem or machine.find("GUID").get("DefaultValue") != draft["guid"]:
        raise ValueError("Draft identity")
    chains = check_xml(machine, [], {"X", "Z"})
    if chains != {"Base": [], "X": [], "Y": [], "Z": [400]}:
        raise ValueError("Unexpected static transformations")
    folder = xml.parent / "Images"
    if {p.name for p in folder.iterdir()} != {"X.osd", "Z.osd"}:
        raise ValueError("Unexpected image set")
    digests = []
    error = 0
    for target, original, points in zip("XZ", images("b" if swapped else "a"),
                                        (HEAD, SLIDE) if swapped else (SLIDE, HEAD), strict=True):
        data = (folder / f"{target}.osd").read_bytes()
        if not check_image(data, split_pose(original)[0], LOCAL[target]):
            raise ValueError("Missing or incorrect pose")
        delta, first = compare_points(data, chains[target], target, points, LOCAL[target])
        if not all(abs(x-y) <= TOLERANCE for x, y in zip(first, FIRST[target][swapped], strict=True)):
            raise ValueError("Unexpected first point")
        error = max(error, delta)
        digests.append(sha256(data).hexdigest())
    print(f"X {FIRST['X'][swapped]}, Z {FIRST['Z'][swapped]}, 72 coordinates, max error {error:.3g}")
    return xml, digests


def verify(server, installation, cam_exe):
    raw = samples()
    saved_layout = (FOLDER / "layout.json").read_bytes()
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "input"
        (source / "images").mkdir(parents=True)
        path = source / "pair.mm.json"
        files = [source / f"images/{i}.osd" for i in range(2)]
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)
        outputs = {}
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=120) as send:
            def call(tool, args, expected=None):
                reply = send("tools/call", dict(name=tool, arguments=args))
                text = reply["content"][0]["text"]
                if expected and reply.get("isError") and text.rsplit(": ", 1)[-1] == expected:
                    return
                if expected or reply.get("isError"):
                    raise ValueError(f"{tool}: {text[:180]}")
                return json.loads(text)

            for mode in ("original", "osd-only", "complete"):
                print(mode)
                path.write_bytes(raw["a"])
                for p, data in zip(files, images("a"), strict=True):
                    p.write_bytes(data)
                args = request(path)
                check_plan(call("check_milling_export", args), json.loads(raw["a"]), "XZ")
                if mode != "original":
                    for p, data in zip(files, images("b"), strict=True):
                        p.write_bytes(data)
                if mode == "complete":
                    path.write_bytes(raw["b"])
                try:
                    check_pin(path.read_bytes(), saved_layout)
                    pin = "ok"
                except ValueError as exc:
                    pin = str(exc)
                if pin != (MISMATCH if mode == "complete" else "ok"):
                    raise ValueError("Unexpected prototype decision")
                before = [p.read_bytes() for p in (path, *files)]
                if mode == "osd-only":
                    call("create_milling_draft", args, "MILLING_INPUT_REJECTED")
                    check_plan(call("check_milling_export", args), json.loads(raw["a"]), "XZ", invalid=True)
                    print("Worker rejected images, preflight reported both OSD_DIGEST_MISMATCH")
                else:
                    draft = call("create_milling_draft", args)
                    outputs[mode] = read_draft(root, draft, mode == "complete")
                if mode == "complete":
                    print("reviewed B")
                    revised = request(path, revised=True)
                    check_plan(call("check_milling_export", revised), json.loads(raw["b"]), "ZX")
                    outputs["reviewed"] = read_draft(root, call("create_milling_draft", revised), False)
                if [p.read_bytes() for p in (path, *files)] != before:
                    raise ValueError("Input changed by server")
                if set(root.glob("*/*/MM_*.xml")) != {xml for xml, _ in outputs.values()}:
                    raise ValueError("Unexpected output after worker call")
        if (len({xml for xml, _ in outputs.values()}) != 3 or outputs["original"][1] != outputs["reviewed"][1]
                or any(x == y for x, y in zip(outputs["original"][1], outputs["complete"][1], strict=True))):
            raise ValueError("Unexpected output identity or image hashes")
        print("Review restored both OSD files byte for byte")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)))
