"""Transfer private C# Twin drafts, then detect a same-size, same-axis image substitution."""
import argparse
import json
import os
from pathlib import Path
from shutil import copyfile, copytree, ignore_patterns
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import saved_points
from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load, stdio_session
from verify_milling_file_sessions import verify_points
from verify_milling_files import compare, parse
from verify_milling_files_mcp import check
from verify_milling_worker import split_pose
from verify_reference_points import ZERO, add, sub, translation
from verify_step_csharp import build, run
from verify_step_csharp_twin import verify as verify_native
from verify_step_fixed_pin import call, compare_orders
from verify_step_nested import TARGETS, controls, step_assembly
from verify_step_reference import inspect, plan, review


def transfer(worker, server, version, installation, cam, dest, sample):
    dest.mkdir()
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "input"
        source.mkdir()
        jobs = {order: run(worker, version, source / order,
                           step_assembly(nested=True, reverse_root=order == "DC"), twin=True)
                for order in ("CD", "DC")}
        original = snapshot(source)
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=120) as send:
            for order, cad in jobs.items():
                case, _ = verify_native(send, version, order, cad)
                args, routes = review(send, case, sample["referencePoints"])
                job = plan(send, args, routes, sample, case)
                draft = call(send, "create_milling_draft", job)
                xml, _ = inspect(send, root, draft, case, job, routes, sample)
                copytree(xml.parent, dest / order)
                with (dest / (order + ".json")).open("x", encoding="utf-8") as file:
                    json.dump(dict(inventory=draft["inventory"], xml=xml.name,
                                   images={case.labels[r["nodeId"]]: r["image"] for r in routes}),
                              file, allow_nan=False)
        after = snapshot(source)
        if any(after.get(p) != h for p, h in original.items()) or len(after) != len(original) + 2:
            raise ValueError("Only two reviewed manifests should be added")
    if root.exists():
        raise ValueError("Original exports or drafts still available")


def read_control(dest, order, sample):
    doc = load(dest / (order + ".json"))
    inventory = parse(json.dumps(doc["inventory"]).encode())
    hashes = {r["path"]: r["sha256"] for r in inventory["files"]}
    if (len(hashes) != 5 or set(doc["images"]) != set(TARGETS)
            or set(hashes) != {doc["xml"], *doc["images"].values()}):
        raise ValueError("Incomplete transfer control")
    return dict(folder=dest / order, saved=inventory, hashes=hashes, xml=doc["xml"],
                images=doc["images"], ref=sample["referencePoints"], axis=sample["workpieceBase"])


def substitute(current, other, version):
    # Keep the original XML and name. The replacement is another X part with the same Matrix.
    dest = current["folder"].with_name(current["folder"].name + "-other")
    name = current["images"]["CA"]
    expected = current["folder"] / name
    replacement = other["folder"] / other["images"]["CB"]
    a, b = expected.read_bytes(), replacement.read_bytes()
    offsets = [split_pose(data)[2] for data in (a, b)]
    if (len(a) != len(b) or len(a) != {"19": 536, "20": 3587}[version] or a == b
            or None in offsets or a[offsets[0]:offsets[0]+128] != b[offsets[1]:offsets[1]+128]):
        raise ValueError("Expected distinct images with identical size and pose")
    copytree(current["folder"], dest, ignore=ignore_patterns(expected.name))
    copyfile(replacement, dest / name)
    return dest


def geometry(folder, source, version):
    schema, = ET.parse(folder / source["xml"]).getroot().findall("SCType[@Type='AbstractMachine']/Schema")
    y, = schema.findall("SCType[@ID='AxisY']")
    x, = y.findall("SCType[@ID='AxisX']")
    z, = schema.findall("SCType[@ID='AxisZ']")
    if list(translation(y)) != source["axis"] or translation(x) != ZERO or translation(z) != ZERO:
        raise ValueError("Unexpected axis chain")
    result, wrong = {}, []
    scale = source.get("twinScale", 1)
    for label, image in source["images"].items():
        axis = x if TARGETS[label] == "X" else z
        key = Path(image).stem
        child, = axis.findall(f"SCType[@ID='{key}']")
        if (translation(child) != ZERO or child.find("ParameterName") is not None
                or child.find("ImageFile").get("DefaultValue").replace(chr(92), "/") != image):
            raise ValueError("Unexpected Fixed link")
        parent = translation(y) if axis is x else ZERO
        points = [add(p, parent) for p in saved_points((folder / image).read_bytes(), [])]
        if len(points) != {"19": 12, "20": 52}[version]:
            raise ValueError("Unexpected point count")
        # Identify from all four corners after placement, independently of the filename.
        found, = [name for name in TARGETS if all(sub(p, source["ref"]["spindleFace"]) in points
                                                 for p in controls(name, scale))]
        if label == "CA" and scale == 1:
            # Independent measurements by @anzory in Research #1, comment 7700791538.
            corners = {"CA": [(-14, 32, -422), (-9, 32, -422), (-14, 39, -422), (-14, 32, -411)],
                       "CB": [(-39, 19, -411), (-39, 24, -411), (-46, 19, -411), (-39, 19, -400)]}
            if not set(corners[found]).issubset(points):
                raise ValueError("Measured Base corners differ from peer controls")
        if found != label:
            wrong.append((label, found))
        result[label] = (key, points)
    return result, wrong


def inspect_copy(send, source, folder, version, changed=False):
    expected = dict(matches=not changed, missing=[], changed=[source["images"]["CA"]] if changed else [], extra=[])
    if compare(folder, source["saved"]) != expected:
        raise ValueError("Unexpected inventory difference")
    check(send, folder, source["saved"], expected)
    verify_points(send, folder, source)
    result, wrong = geometry(folder, source, version)
    if wrong != ([("CA", "CB")] if changed else []):
        raise ValueError("Unexpected geometric substitution")
    return result


def verify(server, builds):
    sample, = [s for s in load(EXAMPLE / "reference-points.json") if s["comment"] == "7696838427"]
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        worker = build(root / "build")
        cases = {}
        for version, installation, cam in builds:
            dest = root / version
            transfer(worker, server, version, installation, cam, dest, sample)
            cd, dc = [read_control(dest, order, sample) for order in ("CD", "DC")]
            cases[version] = [(first, substitute(first, other, version)) for first, other in ((cd, dc), (dc, cd))]
        before = snapshot(root)
        env = dict(MM19_HOME=str(root / "absent"), MM_CAM_EXE=str(root / "absent.exe"))
        with patch.dict(os.environ, env), stdio_session(server, timeout=90) as send:
            for version, pairs in cases.items():
                results = []
                for source, changed in pairs:
                    results.append(inspect_copy(send, source, source["folder"], version))
                    inspect_copy(send, source, changed, version, changed=True)
                print(version, "CD/DC Base max difference", compare_orders(*results),
                      "mm, two same-size CA -> CB replacements detected, AxisY unchanged")
        if snapshot(root) != before:
            raise ValueError("Verification changed a copy or control")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    for v in ("19", "20"):
        for key in ("installation", "cam"):
            parser.add_argument(key + v, type=Path)
    args = parser.parse_args()
    builds = [(v, getattr(args, "installation" + v).resolve(strict=True),
               getattr(args, "cam" + v).resolve(strict=True)) for v in ("19", "20")]
    verify(args.server.resolve(strict=True), builds)
