"""Verify a two-part Swiss OSD draft over MCP stdio and retain its artifacts."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID
import xml.etree.ElementTree as ET

from test_osd_pose import DELTA, expected as posed_fixture
from verify_layout import compare
from verify_milling_worker import split_pose
from verify_step_import_mcp import stdio_session
from verify_swiss_draft_mcp import HOLDER_READBACK, check_xml
from verify_swiss_manual_b_mcp import IDENTITY, check_matrix, check_number, multiply
from verify_swiss_osd_package import ASSEMBLY_TO_X1, BRANCHES, PARENTS, call, fixture, require, setup


PREVIEW = "preview_swiss_osd_package"
DRAFT = "create_swiss_osd_draft"


def check_kinematic_chains(xml_bytes, chains, *, include_y2=False):
    machine, = ET.fromstring(xml_bytes).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    turn_base = "Schema/AxisY1/AxisX1"
    turn = f"{turn_base}/ODTools/ODTurnToolsBlock"
    axial = f"{turn_base}/AxisB/AxialBlock/AxialBlockNode/MainAxialTools"
    paths = {
        "lathe7": (turn, "LatheTools"),
        "axial11": (axial, "AxialTools"),
        "mainSpindle": ("Schema/AxisZ1/AxisC1/MainSpindle", None),
        "subSpindle": ("Schema/AxisX2/AxisZ2/AxisC2/SubSpindle", None),
    }
    if include_y2:
        paths["y2"] = ("Schema/AxisY2", None)
    compare(set(paths), set(chains))
    # Static reference for this Type A fixture, in the base frame at home.
    directions = {
        "Y1": (0, 1, 0), "X1": (1, 0, 0), "B": (1, 0, 0), "X2": (0, 1, 0), "Y2": (1, 0, 0),
        "Z1": (0, 0, -1), "Z2": (0, 0, -1), "C1": (0, 0, 1), "C2": (0, 0, -1),
    }
    omitted = {"ODTools", "AxialBlock", "AxialBlockNode"}
    guids = {}
    for name, (xml_path, tool_group) in paths.items():
        require(machine.find(xml_path) is not None, f"{name}: missing XML path {xml_path}")
        expected = []
        node_path = []
        for tag in xml_path.split("/"):
            node_path.append(tag)
            if tag in omitted:
                continue
            axis = tag.removeprefix("Axis") if tag.startswith("Axis") else None
            role = "Base" if tag == "Schema" else axis or tag
            connection = "Unset" if role == "Base" else "Fixed"
            if axis is not None:
                connection = "Rotary" if axis in {"B", "C1", "C2"} else "Linear"
            expected.append(("/".join(node_path), dict(
                role=role, axis=axis, connection=connection, holderNumber=None)))
        if tool_group is not None:
            tool = machine.find(f"MachineDimensions/{tool_group}/Tool1")
            number = int(tool.find("N").attrib["DefaultValue"])
            expected.append((f"{xml_path}/Tool1", dict(
                role="ToolHolder", axis=None, connection="Fixed", holderNumber=number)))

        chain = chains[name]
        require(isinstance(chain, list) and len(chain) == len(expected), f"{name}: wrong chain length")
        for node, (path, fields) in zip(chain, expected, strict=True):
            compare(fields, {key: value for key, value in node.items() if key not in ("guid", "joint")},
                    f"kinematicChains.{name}:{path}")
            joint = node["joint"]
            if fields["axis"] is None:
                require(joint is None, f"{path}: unexpected joint")
            else:
                state = machine.find(f"MachineStateParameters/Axis{fields['axis']}Pos")
                for key, tag in (("min", "Min"), ("max", "Max"), ("home", "InitialValue")):
                    check_number(joint[key], float(state.find(tag).attrib["DefaultValue"]), f"{path}.{key}")
                design = state.find("DesignTimeValue")
                check_number(joint["design"], float(design.attrib["DefaultValue"]) if design is not None else 0,
                             f"{path}.design")
                compare("deg" if fields["connection"] == "Rotary" else "mm", joint["units"])
                compare(True, joint["limitsEnabled"])
                compare(fields["axis"] == "C2", joint["inverted"])
                check_number(joint["scale"], 1, f"{path}.scale")
                for actual, expected_value in zip(joint["directionInBaseAtHome"], directions[fields["axis"]], strict=True):
                    check_number(actual, expected_value, f"{path}.directionInBaseAtHome")
                if fields["axis"] == "B":
                    compare(state.find("AxisControl").attrib["DefaultValue"], joint["control"])
            guid = UUID(node["guid"])
            require(guid.int != 0, f"{name}: empty GUID at {path}")
            require(guids.setdefault(path, guid) == guid, f"{name}: inconsistent GUID at {path}")
    require(len(set(guids.values())) == len(guids), "Different kinematic nodes share a GUID")


def verify(server, installation, scratch):
    scratch.mkdir()
    source = scratch / "body.osd"
    original = fixture()
    source.write_bytes(original)
    item = dict(path=str(source), sourceSha256=sha256(original).hexdigest())
    with stdio_session(server, installation, scratch, scratch) as send:
        schemas = {tool["name"]: tool["inputSchema"] for tool in send("tools/list", {})["tools"]}
        keys = {"path", "manifestSha256", "setup", "assemblyToX1", "bindings"}
        require(set(schemas[DRAFT]["required"]) == set(schemas[DRAFT]["properties"]) == keys,
                "Unexpected draft arguments")
        for key in keys:
            compare(schemas[PREVIEW]["properties"][key].get("type"),
                    schemas[DRAFT]["properties"][key].get("type"))
        package = call(send, "create_osd_package", units="mm",
                       items=[item, dict(item, deltaRowMajor=[x for row in DELTA for x in row])])
        manifest = Path(package["manifestPath"]).resolve(strict=True)
        require(manifest.is_relative_to(scratch), "Manifest outside scratch")
        raw_manifest = manifest.read_bytes()
        pin = sha256(raw_manifest).hexdigest()
        require(pin == package["manifestSha256"], "Manifest digest mismatch")
        document = json.loads(raw_manifest)
        require((document["schema"], document["units"], document["diagnostics"]) == ("mm.assembly/1", "mm", []),
                "Unexpected manifest metadata")
        nodes = [node for node in document["nodes"] if node["model"] is not None]
        compare(["/Items/0", "/Items/1"], [node["id"] for node in nodes])
        compare(["part-0001.osd", "part-0002.osd"], [node["model"] for node in nodes])
        inputs = {}
        for node, model, content in zip(nodes, document["models"], (original, posed_fixture()), strict=True):
            require(model["path"] == node["model"] and model["sha256"] == sha256(content).hexdigest(),
                    f"Wrong manifest model entry for {node['id']}")
            path = manifest.parent / model["path"]
            require(path.read_bytes() == content, f"Wrong source OSD bytes in {path}")
            inputs[path] = content
        setup_value = setup(45.25, 12.5, center=[12.5, -25.25, 37.75])
        bindings = [dict(nodeId=node["id"], branch=branch) for node, branch in zip(nodes, BRANCHES, strict=True)]
        request = dict(path=str(manifest), manifestSha256=pin, setup=setup_value, bindings=bindings[::-1],
                       assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1))
        preview = call(send, PREVIEW, **request)
        require((preview["schema"], preview["frame"], preview["units"], preview["manifestSha256"])
                == ("mm.swiss-osd-package/1", "X1", "mm", pin), "Unexpected preview metadata")
        check_number(preview["effectiveDeg"], 32.75, "preview effective B")
        swapped = [dict(nodeId=node["id"], branch=branch)
                   for node, branch in zip(nodes, reversed(BRANCHES), strict=True)]
        rejected = send("tools/call", dict(name=DRAFT, arguments={**request, "bindings": swapped}))
        require(rejected.get("isError") and "SWISS_DRAFT_PROFILE" in rejected["content"][0]["text"],
                "Swapped fixed and rotating parts should be rejected")
        result = call(send, DRAFT, **request)

    directory = Path(result["directory"])
    require(directory != scratch and directory.is_relative_to(scratch)
            and directory.resolve(strict=True) == directory and directory.is_dir(), "Unexpected draft directory")
    xml = Path(result["xmlPath"])
    require(xml == directory / (result["id"] + ".xml") and xml.resolve(strict=True) == xml,
            "Unexpected draft XML path")
    version = result["editorVersion"]
    require(version in ("19.0.0.5", "20.0.1.7"), "Unexpected editor version")
    compare(dict(schema="mm.swiss-osd-draft/1", template="Type A (X2 - Y)", units="mm",
                 sourceSha256=pin, manifestSha256=pin, directory=str(directory), temporary=True,
                 id=xml.stem, guid=result["guid"], xmlPath=str(xml), editorVersion=version,
                 holderReadback=HOLDER_READBACK, restoredBlockEnabled=dict(x1Turn=False, bTools1=False),
                 editorVersionStatus="written", editorVerified=False, camVerified=False,
                 motionChecked=False, chChecked=False),
            {key: value for key, value in result.items() if key not in ("images", "inventory", "kinematicChains")})

    files = {xml.name: xml.read_bytes()}
    xml_entries = [entry for entry in result["inventory"]["files"] if entry["path"] == xml.name]
    require(len(xml_entries) == 1 and xml_entries[0]["sha256"] == sha256(files[xml.name]).hexdigest(),
            "Draft XML digest mismatch")
    check_kinematic_chains(files[xml.name], result["kinematicChains"])
    check_xml(xml, setup_value, version, result["guid"], set())
    for row, placement, node, branch, parent in zip(
        result["images"], preview["placements"], nodes, BRANCHES, PARENTS, strict=True
    ):
        model = f"Images/{parent}.osd"
        path = directory / model
        require(path.resolve(strict=True) == path and path.is_file(), f"Unexpected draft image path {path}")
        source_bytes = inputs[manifest.parent / node["model"]]
        saved = files[model] = path.read_bytes()
        source_hash = sha256(source_bytes).hexdigest()
        compare(dict(nodeId=node["id"], branch=branch, parentId=parent,
                     model=node["model"], sha256=source_hash, status="ok"),
                {key: placement[key] for key in ("nodeId", "branch", "parentId", "model", "sha256", "status")})
        compare(dict(nodeId=node["id"], branch=branch, parentId=parent, model=model,
                     sourceOsdSha256=source_hash, sha256=sha256(saved).hexdigest()),
                {key: value for key, value in row.items() if key != "localMatrixRowMajor"})
        body, pose, offset = split_pose(saved)
        source_body, _, source_offset = split_pose(source_bytes)
        require(offset is not None and offset == source_offset and body == source_body,
                f"{model}: changed bytes outside Matrix")
        check_matrix(row["localMatrixRowMajor"], pose, f"{model} local pose")
        parent_pose = preview["axisB"] if branch == "rotating" else IDENTITY
        check_matrix(multiply(parent_pose, pose), placement["matrixRowMajor"], f"{model} pose in X1")

    compare(dict(schema="mm.swiss-files/1", files=[
        dict(path=name, size=len(files[name]), sha256=sha256(files[name]).hexdigest()) for name in sorted(files)
    ]), result["inventory"])
    for path, content in {**inputs, source: original, manifest: raw_manifest}.items():
        require(path.read_bytes() == content, f"Changed input {path}")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Path to MachineMakerMcp.dll")
    parser.add_argument("installation", type=Path, help="Path to the MachineMaker installation")
    parser.add_argument("scratch", type=Path, help="New directory for package, draft, and receipt")
    args = parser.parse_args()
    scratch = args.scratch.resolve()
    result = verify(args.server.resolve(strict=True), args.installation.resolve(strict=True), scratch)
    receipt = scratch / "swiss-osd-draft.json"
    receipt.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(receipt)
