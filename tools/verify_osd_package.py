"""Reopen three OSD packages in a fresh MCP server and verify their milling drafts."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from osd_snap_fixture import fixture
from test_osd_pose import DELTA, expected
from verify_milling_worker import check_image, split_pose
from verify_step_import_mcp import stdio_session


def require(condition, label):
    if not condition:
        raise ValueError(label)


def digest(data):
    return sha256(data).hexdigest()


def call(send, name, **args):
    reply = send("tools/call", dict(name=name, arguments=args))
    if reply.get("isError"):
        raise ValueError((name, reply["content"][0]["text"]))
    return json.loads(reply["content"][0]["text"])


def verify(session, root):
    source = fixture()
    empty = source[:299]
    body, axis = root / "body.osd", root / "empty.osd"
    body.write_bytes(source)
    axis.write_bytes(empty)
    item = dict(path=str(body), sourceSha256=digest(source))
    items = [item, dict(path=str(axis), sourceSha256=digest(empty), allowEmptyAxis=True),
             dict(item, deltaRowMajor=[x for row in DELTA for x in row])]
    outputs = [source, empty, expected()]
    targets = ["Base", "X", "Z"]
    layout = dict(
        nodes=[dict(id="Base", parent=None), dict(id="Y", parent="Base"),
               dict(id="X", parent="Y"), dict(id="Z", parent="Base")],
        bindings=[dict(nodeId=f"/Items/{i}", target=name) for i, name in enumerate(targets)]
    )
    reference = dict(frame="assembly-zero", units="mm", spindleFace=[1, 2, 3], tableCenter=[4, 5, 6])
    with session() as send:
        packages = create_packages(send, root, layout, items, outputs, targets)
        require(body.read_bytes() == source and axis.read_bytes() == empty, "original changed")
    with session() as send:
        results = verify_reopened_packages(send, root, layout, packages, outputs, targets, reference)
        require(body.read_bytes() == source and axis.read_bytes() == empty, "original changed")
    return dict(manifestSha256=layout["manifestSha256"], localZ=results)


def create_packages(send, root, layout, items, outputs, targets):
    packages = {}
    for frame in ("node-local", "Base", "assembly-zero"):
        package = call(send, "create_osd_package", items=items, units="mm", placementFrame=frame)
        manifest = Path(package["manifestPath"]).resolve(strict=True)
        require(manifest.is_relative_to(root), "unexpected package directory")
        pin = layout.setdefault("manifestSha256", package["manifestSha256"])
        require(digest(manifest.read_bytes()) == package["manifestSha256"] == pin, "manifest mismatch")
        preview = call(send, "preview_machine_layout", path=str(manifest), layout=layout)
        require([a["target"] for a in preview["assignments"]] == targets, "wrong bindings")
        for i, (entry, output) in enumerate(zip(package["entries"], outputs, strict=True)):
            require(entry["file"] == f"part-{i+1:04d}.osd", "wrong file")
            require((manifest.parent / entry["file"]).read_bytes() == output, "output bytes")
            require(entry["sourceSha256"] == items[i]["sourceSha256"] and entry["sha256"] == digest(output),
                    "wrong hashes")
            require(entry["snapCount"] == (0 if i == 1 else 3), "wrong Snap count")
            require(entry["matrixRowMajor"] == split_pose(output)[1], "wrong entry Matrix")
        packages[frame] = manifest, package
    return packages


def verify_reopened_packages(send, root, layout, packages, outputs, targets, reference):
    results = {}
    pin = layout["manifestSha256"]
    for frame, (manifest, package) in packages.items():
        reopened = call(send, "inspect_osd_package", path=str(manifest), manifestSha256=pin,
                        placementFrame=frame)
        require(reopened["manifestSha256"] == pin, "reopened manifest mismatch")
        require(reopened["units"] == "mm" and reopened["placementFrame"] == frame, "wrong package frame or units")
        require(reopened["camVerified"] is False, "unexpected CAM verification")
        for key in ("poses", "basePoses", "assemblyPoses"):
            require(reopened[key] == package[key], f"{frame}: different {key} after reopening")

        manifest_data = json.loads(manifest.read_bytes())
        nodes = [node for node in manifest_data["nodes"] if node["model"] is not None]
        want = []
        for i, (entry, node, created, output) in enumerate(
                zip(reopened["entries"], nodes, package["entries"], outputs, strict=True)):
            require((entry["nodeId"], entry["parent"], entry["name"], entry["file"])
                    == (node["id"], node["parent"], node["name"], node["model"]), "wrong reopened entry identity")
            for key in ("nodeId", "file", "sha256", "matrixRowMajor", "snapCount"):
                require(entry[key] == created[key], f"{frame}: different entry {key} after reopening")
            metadata_only = i == 1
            require(entry["metadataOnly"] is metadata_only, "wrong metadata-only flag")
            require(entry["status"] == ("METADATA_ONLY" if metadata_only else "ok"), "wrong entry status")
            require(entry["surfaceVertices"] == (0 if metadata_only else 12), "wrong surface vertex count")
            require([entry["snaps"][key] for key in ("points", "lines", "arcs")]
                    == ([0, 0, 0] if metadata_only else [1, 1, 1]), "wrong snap breakdown")

            matrix = split_pose(output)[1]
            if frame == "Base" and i == 2:
                matrix[11] -= 400
            elif frame == "assembly-zero":
                origin = reference["tableCenter" if i == 1 else "spindleFace"]
                for k, shift in enumerate(origin):
                    matrix[4*k + 3] -= shift
            want.append(matrix)
        args = dict(path=str(manifest), layout=layout)
        if frame == "node-local":
            poses = reopened["poses"]
        elif frame == "Base":
            poses = call(send, "localize_milling_poses", **args, basePoses=reopened["basePoses"])["poses"]
        else:
            args.update(referencePoints=reference, assemblyPoses=reopened["assemblyPoses"])
            poses = call(send, "localize_assembly_poses", **args)["poses"]
        args.update(poses=poses, allowEmptyAxes=["X"])
        plan = call(send, "check_milling_export", **args)
        require(plan["inputsAccepted"] and not plan["blockers"], "blocked export")
        require([a["matrixRowMajor"] for a in plan["assignments"]] == want, "unexpected poses")
        require([a["status"] for a in plan["assignments"]] == ["ok", "EMPTY_AXIS", "ok"], "axis status")
        draft = call(send, "create_milling_draft", **args)
        require(draft["readBack"] and draft["imageCount"] == 3, "missing native readback")
        require(not any(draft[k] for k in ("camVerified", "motionChecked", "chChecked")), "unexpected flags")
        folder = Path(draft["xml"]).resolve(strict=True).parent / "Images"
        require(folder.resolve().is_relative_to(root), "unexpected image directory")
        for i, name in enumerate(targets):
            data = (folder / f"{name}.osd").read_bytes()
            check_image(data, split_pose(outputs[i])[0], want[i])
        results[frame] = [row[11] for row in want]
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path)
    parser.add_argument("cam_exe", type=Path, help="Path provider for the worker. CAM is not started.")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-osd-package-") as temp:
        root = Path(temp).resolve()
        scratch = root / "scratch"
        scratch.mkdir()
        server = args.server.resolve(strict=True)
        installation = args.installation.resolve(strict=True)

        def session():
            return stdio_session(server, installation, root, scratch)

        with patch.dict(os.environ, MM_CAM_EXE=str(args.cam_exe.resolve(strict=True))):
            print(json.dumps(verify(session, root)))
