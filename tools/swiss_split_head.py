"""Build a synthetic split Swiss head via MCP stdio, without MachineMaker."""
import argparse
import json
import math
import os
from pathlib import Path
from unittest.mock import patch

from verify_exchange import stdio_session
from verify_swiss_osd_package import call, require

CENTER = [12.5, -25.25, 37.75]
IDENTITY = [int(i % 5 == 0) for i in range(16)]
BRANCHES = ("fixed", "rotating")
ANGLES = (0, 45.25, 90)


def cheek(rotating):
    """Extrude two counterclockwise YZ loops along X. The local origin is the pivot."""
    count = 48
    vertices, triangles = [], []
    for x in ((0.25, 10.25) if rotating else (-10.25, -0.25)):
        for i in range(count):
            angle = math.tau * i / count
            y, z = math.cos(angle), math.sin(angle)
            # Round the four corners of the fixed plate. Extend the moving hub toward +Y.
            if rotating:
                outer = 15 if y <= 0 else max(15, min(32 / y, 16 / (abs(z) + y / 4)))
            else:
                outer = min(20, 16 / max(abs(y), abs(z)))
            for radius in (6, outer):
                vertices.append([x, round(radius * y, 6), round(radius * z, 6)])

    def quad(a, b, c, d):
        triangles.extend([[a, b, c], [a, c, d]])

    layer = 2 * count
    for i in range(count):
        a, b = 2 * i, 2 * ((i + 1) % count)
        c, d = a + layer, b + layer
        quad(a, b, b + 1, a + 1)          # -X
        quad(c, c + 1, d + 1, d)          # +X
        quad(a + 1, b + 1, d + 1, c + 1)  # outer wall
        quad(a, c, d, b)                  # through bore

    pose = IDENTITY.copy()
    pose[3:12:4] = CENTER
    return dict(vertices=vertices, triangles=triangles, matrixRowMajor=pose,
                color=[0.1, 0.48, 0.82] if rotating else [0.94, 0.65, 0.21])


def apply(matrix, point):
    return [sum(a*b for a, b in zip(matrix[i:i+4], [*point, 1], strict=True)) for i in (0, 4, 8)]


def build(send):
    meshes = [call(send, "create_osd_mesh", **cheek(branch == "rotating")) for branch in BRANCHES]
    items = [dict(path=m["path"], sourceSha256=m["sha256"]) for m in meshes]
    package = call(send, "create_osd_package", items=items, units="mm", placementFrame="assembly-zero")
    request = dict(path=package["manifestPath"], manifestSha256=package["manifestSha256"],
                   assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=IDENTITY),
                   bindings=[dict(nodeId=f"/Items/{i}", branch=b) for i, b in enumerate(BRANCHES)],
                   setup=dict(initialDeg=45.25, designDeg=0, centerInX1Mm=CENTER, thicknessMm=10))
    poses = []
    for angle in ANGLES:
        args = request | dict(setup=request["setup"] | dict(initialDeg=angle))
        poses.append(call(send, "preview_swiss_osd_package", **args))
    images = call(send, "create_swiss_osd_images", **request)
    return request, meshes, poses, images


def check(send, request, meshes, poses, images):
    # Reopen the local OSDs. Their coordinates are relative to the parent, not yet in X1.
    local = {}
    for branch, parent, source, image in zip(BRANCHES, ("AxisX1", "AxisB"), meshes, images["images"], strict=True):
        require((image["branch"], image["parentId"]) == (branch, parent), "wrong branch")
        path = Path(images["directory"]) / image["model"]
        mesh = call(send, "inspect_osd_mesh", path=str(path), sourceSha256=image["sha256"],
                    placed=False, triangleCount=1024)
        require(mesh["payloadSha256"] == source["payloadSha256"] and mesh["triangleCount"] == 384
                and mesh["matrixRowMajor"] == image["localMatrixRowMajor"], "unexpected mesh")
        local[branch] = mesh

    summary = []
    for angle, pose in zip(ANGLES, poses, strict=True):
        require(pose["effectiveDeg"] == angle and pose["axisB"][3:12:4] == CENTER
                and pose["manifestSha256"] == request["manifestSha256"], "unexpected rotation")
        placed = {}
        for branch, row in zip(BRANCHES, pose["placements"], strict=True):
            mesh = local[branch]
            matrix = row["matrixRowMajor"]
            require(row["branch"] == branch and math.dist(apply(matrix, [0, 0, 0]), CENTER) < 1e-9,
                    "pivot mismatch")
            points = [apply(matrix, p) for p in mesh["vertices"]]
            parent = IDENTITY if branch == "fixed" else pose["axisB"]
            for p, expected in zip(mesh["vertices"], points, strict=True):
                actual = apply(parent, apply(mesh["matrixRowMajor"], p))
                require(math.dist(actual, expected) < 1e-9, "saved placement differs from preview")
            placed[branch] = points

        require(local["fixed"]["matrixRowMajor"] == meshes[0]["matrixRowMajor"], "fixed cheek moved")
        gap = min(p[0] for p in placed["rotating"]) - max(p[0] for p in placed["fixed"])
        index = local["rotating"]["vertices"].index([10.25, 32, 0])
        tip = placed["rotating"][index]
        t = math.radians(angle)
        expected = [CENTER[0]+10.25, CENTER[1]+32*math.cos(t), CENTER[2]+32*math.sin(t)]
        require(abs(gap-0.5) < 1e-9 and math.dist(tip, expected) < 1e-9, "unexpected gap or tip")
        summary.append(dict(bDeg=angle, axialGapMm=gap, tipInX1Mm=tip))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("new_directory", type=Path)
    args = parser.parse_args()
    server = args.server.resolve(strict=True)
    root = args.new_directory.resolve()
    root.mkdir()
    for name in ("tmp", "temp"):
        (root / name).mkdir()
    with patch.dict(os.environ, TMP=str(root / "tmp"), TEMP=str(root / "temp"),
                    TMPDIR=str(root / "tmp"), MM_CAM_EXE=str(root / "absent.exe")):
        with stdio_session(server, root / "absent") as send:
            request, meshes, poses, images = build(send)
            summary = check(send, request, meshes, poses, images)
    report = dict(request=request, images=images, results=summary, camVerified=False,
                  motionChecked=False, chChecked=False)
    with (root / "split-head.json").open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
