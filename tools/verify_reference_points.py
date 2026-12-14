"""Verify the two MM-09 reference point examples through new MachineCore drafts."""
import argparse
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from verify_base_points import EXAMPLE, FACES, TOLERANCE, saved_points, tetrahedron
from verify_machine_card import bitmap
from verify_milling_worker import IDENTITY, check_image, split_pose

ZERO = (0, 0, 0)
Z400 = (0, 0, 400)
POINTS = {"X": ((12, 34, 56), (13, 34, 56), (12, 35, 56), (12, 34, 57)),
          "Z": ((2, 3, 5), (3, 3, 5), (2, 4, 5), (2, 3, 6))}


def add(a, b):
    return tuple(x + y for x, y in zip(a, b, strict=True))


def sub(a, b):
    return tuple(x - y for x, y in zip(a, b, strict=True))


def pose(xyz, rotated=False):
    matrix = list(IDENTITY)
    if rotated:
        matrix[:2], matrix[4:6] = [0, -1], [1, 0]
    matrix[3:12:4] = xyz
    return matrix


def joint_offsets(ref, strategy):
    if (not isinstance(ref, dict) or set(ref) != {"units", "frame", "spindleFace", "tableCenter"} or ref["units"] != "mm"
            or ref["frame"] != "assembly-zero" or strategy not in ("holders", "axes")):
        raise ValueError("REFERENCE_FORMAT")
    face, table = ref["spindleFace"], ref["tableCenter"]
    for v in (face, table):
        if not isinstance(v, list) or len(v) != 3 or not all(type(x) in (float, int) and isfinite(x) for x in v):
            raise ValueError("REFERENCE_FORMAT")
    center = sub(table, face)
    if not all(isfinite(x) for x in center):
        raise ValueError("REFERENCE_FORMAT")
    # The Workpiece connector owns the entire offset serialized in its XML wrapper.
    if strategy == "holders":
        return dict(Z=Z400, Y=ZERO, X=ZERO, Tool=sub(ZERO, Z400), Workpiece=center)
    return dict(Z=ZERO, Y=center, X=ZERO, Tool=ZERO, Workpiece=ZERO)


def prepare(ref, strategy, explicit=None):
    joints = joint_offsets(ref, strategy)
    face = ref["spindleFace"]
    frames = {"Z": joints["Z"], "X": add(joints["Y"], joints["X"])}
    local = {"X": pose(sub(sub(ZERO, face), frames["X"])),
             "Z": pose(sub(sub((140, -49, 545), face), frames["Z"]), rotated=True)}
    if explicit is not None:
        if (not isinstance(explicit, dict) or explicit.keys() != local.keys()
                or any(not isinstance(row, list) or len(row) != 16 or
                       any(type(v) not in (int, float) or not isfinite(v) for v in row)
                       for row in explicit.values()) or explicit != local):
            raise ValueError("REFERENCE_CONFLICT")
    return joints, local


def translation(node):
    xyz = list(ZERO)
    for op in node.findall("Matrix/SCType"):
        tag = op.get("Type")
        if tag not in ("TTranslateX", "TTranslateY", "TTranslateZ"):
            raise ValueError("Unexpected XML transform")
        xyz["XYZ".index(tag[-1])] += float(op.attrib["DefaultValue"])
    return tuple(xyz)


def verify_output(folder, report, sample, joints, plan, bodies):
    xml, = folder.glob("*.xml")
    m, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    if (xml.stem != report["id"] or m.get("ID") != xml.stem or report["nodes"] != 5
            or m.find("GUID").get("DefaultValue") != report["guid"] or report["axesCount"] != 4
            or m.find("Image").get("DefaultValue") != "Preview.bmp" or m.find("Group").get("DefaultValue") != "Milling"
            or (folder / "Preview.bmp").read_bytes() != bitmap()):
        raise ValueError("Unexpected draft or card")
    schema = m.find("Schema")

    def child(parent, name):
        node, = parent.findall(f"SCType[@ID='{name}']")
        return node

    z, y = child(schema, "AxisZ"), child(schema, "AxisY")
    x = child(y, "AxisX")
    wrapper = child(x, "WorkpieceWorkpieceWrapper")
    tool, work = child(z, "Tool"), child(wrapper, "Workpiece")
    if tool.get("Type") != "TToolHolderNode" or work.get("Type") != "TWorkpieceHolderNode":
        raise ValueError("Incorrect holder types")
    parents = {c: p for p in m.iter() for c in p}

    def world(node):
        result = ZERO
        while node is not m:
            result = add(result, translation(node))
            node = parents[node]
        return result

    center = tuple(sample["workpieceBase"])
    if world(tool) != ZERO or world(work) != center or translation(work) != ZERO:
        raise ValueError("Holder chain changed")
    for key, node in {"Y": y, "X": x, "Z": z, "Tool": tool, "Workpiece": wrapper}.items():
        if translation(node) != joints[key]:
            raise ValueError(f"Local translation changed on {key}")
    expected = {key: pose(joints[key]) for key in "XYZ"}
    expected.update(Tool=pose(ZERO), Workpiece=pose(center),
                    ToolLocal=pose(joints["Tool"]), WorkpieceLocal=pose(joints["Workpiece"]))
    if report["initial"] != expected or report["loadedFrames"] != expected:
        raise ValueError("MachineCore disagrees with XML or initial transforms")
    face = sample["referencePoints"]["spindleFace"]
    digests = {}
    error = 0
    for key, node in (("X", x), ("Z", z)):
        path = f"Images/{key}.osd"
        if node.find("ImageFile").get("DefaultValue").replace(chr(92), "/") != path:
            raise ValueError("Image path")
        data = (folder / path).read_bytes()
        check_image(data, bodies[key], plan[key]["matrix"])
        digests[key] = sha256(data).hexdigest()
        actual = [add(world(node), p) for p in saved_points(data, [])]
        points = []
        for triangle in FACES:
            for index in triangle:
                a, b, c = POINTS[key][index]
                assembly = (a, b, c) if key == "X" else (140-b, -49+a, 545+c)
                points.append(sub(assembly, face))
        errors = [abs(a-b) for pair in zip(actual, points, strict=True) for a, b in zip(*pair, strict=True)]
        if not all(e <= TOLERANCE for e in errors) or points[0] != tuple(sample["firstBase"][key]):
            raise ValueError(f"Unexpected vertices in Base on {key}")
        error = max(error, *errors)
    if "parameters" in sample:
        # Arithmetic only, using the axis directions read from the XML.
        def shift(node, value):
            return tuple(float(node.find("Direction/" + k).get("DefaultValue")) * value for k in "XYZ")
        dx, dy, dz = sample["parameters"]
        delta = sub(add(world(tool), shift(z, dz)), add(add(world(work), shift(x, dx)), shift(y, dy)))
        if delta != tuple(sample["toolMinusWorkpiece"]):
            raise ValueError("Unexpected relative position")
    return digests, error


def verify(server, installation, cam):
    probe = Path(__file__).with_name("Probe-FixedImages.ps1").resolve()
    for sample in json.loads((EXAMPLE / "reference-points.json").read_text(encoding="utf-8")):
        for strategy in ("holders", "axes"):
            joints, local = prepare(sample["referencePoints"], strategy)
            prepare(sample["referencePoints"], strategy, explicit=local)
            # Replace the Z translation with the X translation, keeping its rotation.
            wrong = local["Z"].copy()
            wrong[3:12:4] = local["X"][3:12:4]
            try:
                prepare(sample["referencePoints"], strategy, explicit=dict(local, Z=wrong))
            except ValueError as exc:
                if str(exc) != "REFERENCE_CONFLICT":
                    raise
            else:
                raise ValueError("Wrong pose accepted")
            with TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                (root / "Preview.bmp").write_bytes(bitmap())
                plan, bodies = {}, {}
                for key, source in (("X", "Slide"), ("Z", "Head")):
                    data = tetrahedron(POINTS[key], IDENTITY)
                    (root / f"{source}.osd").write_bytes(data)
                    bodies[key] = split_pose(data)[0]
                    plan[key] = dict(source=source, matrix=local[key], sha256=sha256(data).hexdigest())
                (root / "translations.json").write_text(json.dumps(joints), encoding="utf-8")
                (root / "cases.json").write_text(json.dumps(plan), encoding="utf-8")
                result = subprocess.run(["pwsh", "-NoProfile", "-File", str(probe), "-Server", str(server),
                                         "-MachineMaker", str(installation), "-CamExe", str(cam),
                                         "-CaseRoot", temp, "-OccurrencePlan", "-CardCase", "Selective",
                                         "-ReferencePlan"], cwd=root, env=dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp),
                                        capture_output=True, timeout=90)
                if result.returncode:
                    raise ValueError(result.stderr.decode("utf-8", "replace")[-950:])
                first, second = json.loads(result.stdout.decode("utf-8-sig"))
                start, = root.glob("MM09_*")
                before = verify_output(start, first, sample, joints, plan, bodies)
                after = verify_output(root / "restored", second, sample, joints, plan, bodies)
                if before != after or first != second:
                    raise ValueError("Identity, frames or OSD changed on the second pass")
                print(sample["comment"], strategy, "two reads, 144 vertex coordinates, max error", before[1])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
