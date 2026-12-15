"""Reopen a synthetic OSD package and verify its Swiss placements and snaps in X1."""

import argparse
from hashlib import sha256
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from osd_snap_fixture import fixture
from test_osd_pose import DELTA, expected as posed_fixture
from verify_step_import_mcp import stdio_session
from verify_swiss_manual_b_mcp import check_matrix, check_number, setup


ASSEMBLY_TO_X1 = [0, -1, 0, 8.5, 1, 0, 0, -17.25, 0, 0, 1, 32.75, 0, 0, 0, 1]
BRANCHES = ("fixed", "rotating")
PARENTS = ("AxisX1", "AxisB")


def require(condition, label):
    if not condition:
        raise ValueError(label)


def call(send, tool, **arguments):
    result = send("tools/call", dict(name=tool, arguments=arguments))
    content = result["content"]
    require(not result.get("isError") and len(content) == 1 and content[0].get("type") == "text",
            f"{tool}: unexpected MCP response {content!r}")
    return json.loads(content[0]["text"])


def project(vector, rotating, angle, center, *, direction=False):
    # Original OSD Matrix is Rz(+90°) followed by translation.
    x, y, z = vector
    x, y, z = -y, x, z
    if not direction:
        x, y, z = x + 20, y - 30, z + 50
    if rotating:
        x, y, z = x, -z, y
        if not direction:
            x, y, z = x + 7, y - 11, z + 13
    x, y, z = -y, x, z
    if not direction:
        x, y, z = x + 8.5, y - 17.25, z + 32.75
    if rotating:
        _, cy, cz = (0, 0, 0) if direction else center
        c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        y, z = cy + c * (y - cy) - s * (z - cz), cz + s * (y - cy) + c * (z - cz)
    return x, y, z


def matrix(rotating, angle, center):
    basis = [(1, 0, 0), (0, 1, 0), (0, 0, 1)]
    columns = [project(vector, rotating, angle, center, direction=True) for vector in basis]
    columns.append(project((0, 0, 0), rotating, angle, center))
    return [component for row in zip(*columns, strict=True) for component in row] + [0, 0, 0, 1]


def check_vector(actual, expected, label):
    require(isinstance(actual, list) and len(actual) == 3, f"{label}: expected three coordinates")
    for axis, value, wanted in zip("xyz", actual, expected, strict=True):
        check_number(value, wanted, f"{label}.{axis}")


def verify_snaps(row, rotating, angle, center, label):
    origin = (1, 2, 3)
    positions = (
        {"position": origin},
        {"start": origin, "end": (1, 2, 14)},
        {"center": origin, "start": (6, 2, 3), "end": (1, 7, 3)},
    )
    normals = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
    snaps = row["snapPreview"]
    require(row["snapCount"] == len(snaps) == 3, f"{label}: expected point, line and arc")
    for index, (snap, points, normal) in enumerate(zip(snaps, positions, normals, strict=True)):
        name = f"{label}.snapPreview[{index}]"
        require(snap["index"] == index and snap["opcode"] == 8 + index, f"{name}: wrong snap identity")
        for field, local in points.items():
            check_vector(snap["geometry"][field], project(local, rotating, angle, center), f"{name}.{field}")
        file_normal = project(normal, rotating, angle, center, direction=True)
        check_vector(snap["geometry"]["normal"], file_normal, f"{name}.geometry.normal")
        check_vector(snap["readerNormal"], tuple(-value for value in file_normal), f"{name}.readerNormal")
    check_number(snaps[2]["geometry"]["radius"], 5, f"{label}.arc.radius")


def verify_preview(send, manifest, pin, items, value):
    angle = value["initialDeg"] - value["designDeg"]
    center = value["centerInX1Mm"]
    label = f"{angle:+g}°"
    payload = call(send, "preview_swiss_osd_package", path=str(manifest), manifestSha256=pin, setup=value,
                   assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1),
                   bindings=[dict(nodeId=item["nodeId"], branch=item["branch"]) for item in reversed(items)])
    require((payload["frame"], payload["units"], payload["manifestSha256"]) == ("X1", "mm", pin),
            f"{label}: wrong frame, units or manifest hash")
    for name in ("camVerified", "motionChecked", "chChecked"):
        require(payload[name] is False, f"{label}: expected {name}=false")
    check_number(payload["effectiveDeg"], angle, f"{label}.effectiveDeg")

    fields = ("nodeId", "model", "sha256", "branch", "parentId", "status")
    points = {}
    for row, item in zip(payload["placements"], items, strict=True):
        name = f'{label} {item["nodeId"]}'
        require(all(row[key] == item[key] for key in fields), f"{name}: wrong placement identity or status")
        rotating = item["branch"] == "rotating"
        check_matrix(row["neutralMatrixRowMajor"], matrix(rotating, 0, center), f"{name}.neutralMatrixRowMajor")
        check_matrix(row["matrixRowMajor"], matrix(rotating, angle, center), f"{name}.matrixRowMajor")
        verify_snaps(row, rotating, angle, center, name)
        points[item["branch"]] = [round(x, 6) for x in row["snapPreview"][0]["geometry"]["position"]]
    return dict(effectiveDeg=angle, centerInX1Mm=center, pointsInX1Mm=points)


def verify(server, root):
    scratch = root / "scratch"
    scratch.mkdir()
    absent = root / "absent"
    source = root / "body.osd"
    original = fixture()
    source.write_bytes(original)
    item = dict(path=str(source), sourceSha256=sha256(original).hexdigest())
    with stdio_session(server, absent, root, scratch) as send:
        package = call(send, "create_osd_package", units="mm",
                       items=[item, dict(item, deltaRowMajor=[x for row in DELTA for x in row])])

    manifest = Path(package["manifestPath"]).resolve(strict=True)
    require(manifest.is_relative_to(scratch), "manifest outside the isolated TEMP")
    raw = manifest.read_bytes()
    pin = sha256(raw).hexdigest()
    require(pin == package["manifestSha256"], "manifest hash mismatch")
    data = json.loads(raw)
    require(data["schema"] == "mm.assembly/1" and data["units"] == "mm", "wrong manifest schema or units")
    nodes = [node for node in data["nodes"] if node["model"] is not None]
    require([node["id"] for node in nodes] == ["/Items/0", "/Items/1"], "wrong manifest occurrence order")
    require([node["model"] for node in nodes] == ["part-0001.osd", "part-0002.osd"],
            "wrong manifest model order")
    expected_models = (original, posed_fixture())
    items = []
    for node, model, content, branch, parent in zip(nodes, data["models"], expected_models,
                                                    BRANCHES, PARENTS, strict=True):
        digest = sha256(content).hexdigest()
        require((model["path"], model["sha256"]) == (node["model"], digest), "wrong manifest model hash")
        require((manifest.parent / model["path"]).read_bytes() == content, f"{branch}: wrong OSD bytes")
        items.append(dict(nodeId=node["id"], model=model["path"], sha256=digest, branch=branch,
                          parentId=parent, status="ok"))

    values = (setup(45, 45), setup(90, 0), setup(0, 90), setup(58.25, 25.5, 23.75, [-8.75, 43.5, -11.125]))
    with stdio_session(server, absent, root, scratch) as send:
        cases = [verify_preview(send, manifest, pin, items, value) for value in values]
    require(source.read_bytes() == original and manifest.read_bytes() == raw, "source or manifest changed")
    for item, content in zip(items, expected_models, strict=True):
        require((manifest.parent / item["model"]).read_bytes() == content, f'{item["branch"]}: model changed')
    return dict(manifestSha256=pin, modelSha256={item["branch"]: item["sha256"] for item in items}, cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Path to MachineMakerMcp.dll")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-osd-package-") as temp:
        with patch.dict(os.environ, MM_CAM_EXE=str(Path(temp) / "absent.exe")):
            print(json.dumps(verify(args.server.resolve(strict=True), Path(temp).resolve())))
