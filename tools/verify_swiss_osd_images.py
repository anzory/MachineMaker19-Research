"""Verify Swiss OSD images after EOF over stdio without MachineCore."""

import argparse
from hashlib import sha256
import json
import os
import struct
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_import_mcp import stdio_session
from verify_swiss_manual_b_mcp import check_matrix, setup
from verify_swiss_osd_package import ASSEMBLY_TO_X1, call, check_vector, fixture, posed_fixture, require


TOOL = "create_swiss_osd_images"
CASES = (
    ("rotating", "AxisB", [-1, 0, 0, 22, 0, -1, 0, 35, 0, 0, 1, 57, 0, 0, 0, 1]),
    ("fixed", "AxisX1", [-1, 0, 0, 38.5, 0, -1, 0, 2.75, 0, 0, 1, 82.75, 0, 0, 0, 1]),
)


def check_schema(schemas):
    keys = {"path", "manifestSha256", "setup", "assemblyToX1", "bindings"}
    schema = schemas[TOOL]
    properties = schema["properties"]
    preview = schemas["preview_swiss_osd_package"]["properties"]
    # Each revision appended one optional argument. Ignore JSON property order.
    history = ("groupByBranch", "rebaseTranslations", "rebaseOrientations",
               "holderSnaps", "checkSeparation", "swissHeadAnglesDeg")
    options = set(properties) - keys
    require(set(schema["required"]) == keys and keys <= set(properties)
            and options == set(history[:len(options)]), "Unexpected image tool arguments")
    for key in keys:
        compare(preview[key].get("type"), properties[key].get("type"), key)
    for key in options:
        field = properties[key]
        if key == "holderSnaps":
            compare(preview[key].get("type"), field.get("type"), key)
            require(field.get("default", False) is None, "holderSnaps must default to null")
        elif key == "swissHeadAnglesDeg":
            require(field.get("type") in (["array", "null"], ["null", "array"])
                    and field.get("items", {}).get("type") == "number"
                    and field.get("default", False) is None, "Unexpected swissHeadAnglesDeg schema")
        else:
            compare("boolean", field.get("type"), key)
            require(field.get("default") is False, f"{key} must default to false")


def verify(server, root):
    scratch = root / "scratch"
    scratch.mkdir()
    absent = root / "absent"
    sources = {}
    items = []
    for (branch, _, _), content in zip(CASES, (posed_fixture(), fixture()), strict=True):
        source = root / f"{branch}.osd"
        source.write_bytes(content)
        sources[source] = content
        items.append(dict(path=str(source), sourceSha256=sha256(content).hexdigest()))
    with stdio_session(server, absent, root, scratch) as send:
        package = call(send, "create_osd_package", units="mm", items=items)

    manifest = Path(package["manifestPath"]).resolve(strict=True)
    require(manifest.is_relative_to(scratch), "Manifest outside isolated TEMP")
    raw = manifest.read_bytes()
    pin = sha256(raw).hexdigest()
    compare(pin, package["manifestSha256"])
    document = json.loads(raw)
    compare(("mm.assembly/1", "mm"), (document["schema"], document["units"]))
    nodes = [node for node in document["nodes"] if node["model"] is not None]
    compare(["/Items/0", "/Items/1"], [node["id"] for node in nodes])
    models = {}
    for node, model, content in zip(nodes, document["models"], sources.values(), strict=True):
        compare((node["model"], sha256(content).hexdigest()), (model["path"], model["sha256"]))
        path = manifest.parent / node["model"]
        require(path.read_bytes() == content, f"{path}: wrong package OSD bytes")
        models[path] = content
    bindings = [dict(nodeId=node["id"], branch=branch)
                for node, (branch, _, _) in zip(nodes, CASES, strict=True)]
    previous_dirs = set(scratch.iterdir())
    with stdio_session(server, absent, root, scratch) as send:
        schemas = {tool["name"]: tool["inputSchema"] for tool in send("tools/list", {})["tools"]}
        check_schema(schemas)
        result = call(send, TOOL, path=str(manifest), manifestSha256=pin, bindings=bindings[::-1],
                      setup=setup(45.25, 12.5, center=[12.5, -25.25, 37.75]),
                      assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))
    # The new images must remain usable by the next MCP session.
    rows = result.pop("images")
    directory = Path(result["directory"])
    require(directory.parent == scratch and directory not in previous_dirs
            and directory.resolve(strict=True) == directory and directory.is_dir(),
            "Unexpected image directory")
    compare(dict(schema="mm.swiss-osd-images/1", template="Type A (X2 - Y)", manifestSha256=pin,
                 units="mm", directory=str(directory), temporary=True, machineCoreVerified=False,
                 camVerified=False, motionChecked=False, chChecked=False, diagnostics=[]), result)
    require(isinstance(rows, list), "Expected an array of image records")
    compare({"AxisB.osd", "AxisX1.osd"}, {path.name for path in directory.iterdir()})
    for row, node, source, (branch, parent, expected) in zip(
        rows, nodes, models.values(), CASES, strict=True
    ):
        model = f"{parent}.osd"
        path = directory / model
        require(path.resolve(strict=True) == path and path.is_file(), f"Unexpected image path {path}")
        saved = path.read_bytes()
        check_matrix(row.pop("localMatrixRowMajor"), expected, f"{model} receipt matrix")
        snaps = row.pop("snaps")
        compare([1, 1, 1], [snaps[k] for k in ("points", "lines", "arcs")])
        compare(dict(nodeId=node["id"], branch=branch, parentId=parent, model=model, sourceModel=node["model"],
                     sourceOsdSha256=sha256(source).hexdigest(), sha256=sha256(saved).hexdigest(),
                     snapCount=3, status="ok"), row)
        source_body, _, source_offset = split_pose(source)
        body, pose, offset = split_pose(saved)
        require(offset is not None and offset == source_offset and body == source_body,
                f"{model}: changed bytes outside Matrix")
        check_matrix(pose, expected, f"{model} stored matrix")
        if branch == "rotating":
            opcode, x, y, z = struct.unpack_from("<B3d", saved, len(saved) - (49 + 73 + 105))
            compare(8, opcode)
            point = [sum(a*b for a, b in zip(pose[r:r+4], (x, y, z, 1), strict=True)) for r in (0, 4, 8)]
            check_vector(point, (21, 33, 60), "AxisB point snap")

    require(set(scratch.iterdir()) == previous_dirs | {directory}, "Unexpected files after EOF")
    require(manifest.read_bytes() == raw, "Manifest changed")
    for path, content in (sources | models).items():
        require(path.read_bytes() == content, f"{path}: input OSD changed")
    return dict(manifestSha256=pin, images=len(rows))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Path to MachineMakerMcp.dll")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-osd-images-") as temp:
        root = Path(temp).resolve()
        with patch.dict(os.environ, MM_CAM_EXE=str(root / "absent.exe")):
            print(json.dumps(verify(args.server.resolve(strict=True), root)))
