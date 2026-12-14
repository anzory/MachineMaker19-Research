"""Compare static AxisY against assembly-zero points for the pinned MM-09 Z/YX model only."""
from hashlib import sha256
import json
from math import isfinite
import re
import xml.etree.ElementTree as ET

from verify_reference_points import EXAMPLE, ZERO, joint_offsets, sub

TEMPLATE = "MillMachine_3d_Z_Tool_YX_Workpiece"
XML = EXAMPLE / "reference-mcp20/MM_772a45664eec40bfb518478b5682f5f9.xml"
DIGEST = "519498217aeafd381c4ceab1703a07aa88924d8a201a2d98be268cd85478c38c"
TOLERANCE = 1e-8
UNSUPPORTED = "REFERENCE_NOT_APPLICABLE"


def require(ok):
    if not ok:
        raise ValueError(UNSUPPORTED)


def one(parent, path):
    nodes = parent.findall(path)
    require(len(nodes) == 1)
    return nodes[0]


def number(text):
    require(re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text or ""))
    value = float(text)
    require(isfinite(value))
    return value


def shift(node):
    # A missing Matrix or missing translation component means zero in this template.
    matrices = node.findall("Matrix")
    require(len(matrices) <= 1 and not node.findall("SCType[@Type='Matrix']"))
    if not matrices:
        return ZERO
    matrix = matrices[0]
    require(len(matrix) > 0 and not (matrix.text or "").strip() and not matrix.attrib)
    components = {}
    ids = set()
    for op in matrix:
        kind, key = op.get("Type"), op.get("ID")
        require(op.tag == "SCType" and not len(op) and key and key not in ids
                and not (op.text or "").strip() and not (op.tail or "").strip()
                and set(op.attrib) == {"ID", "Type", "DefaultValue"}
                and kind in ("TTranslateX", "TTranslateY", "TTranslateZ") and kind not in components)
        ids.add(key)
        components[kind] = number(op.get("DefaultValue"))
    return tuple(components.get("TTranslate" + a, 0.0) for a in "XYZ")


def axis_y(root):
    """Only for the pinned buffer or newly constructed in-memory controls. No file resolution."""
    require(root.tag == "SCCollection")
    machine = one(root, "SCType[@Type='AbstractMachine']")
    schema = one(machine, "Schema")
    states = one(machine, "MachineStateParameters")
    require(len(states.findall("SCType")) == 3)

    def child(parent, key, kind):
        node = one(schema, f".//SCType[@ID='{key}']")
        require(node in parent and node.get("Type") == kind)
        return node

    def axis(parent, address, direction):
        key = "Axis" + address
        node = child(parent, key, "TMachineAxis")
        require(one(node, "AxisType").get("DefaultValue") == "Linear")
        parameter = key + "Pos"
        require(one(node, "ParameterName").get("DefaultValue") == parameter)
        state = one(states, f"SCType[@ID='{parameter}']")
        require(state.get("Type") == "TMachineStateParameter"
                and one(state, "Address").get("DefaultValue") == address)
        d = one(node, "Direction")
        require(tuple(number(one(d, a).get("DefaultValue")) for a in "XYZ") == direction)
        return node

    parameters = child(schema, "MechanismParameters", "String")
    marker = child(parameters, "GenericMachine_Template", "String")
    require(marker.get("DefaultValue") == TEMPLATE)
    y = axis(schema, "Y", (0, -1, 0))
    x = axis(y, "X", (-1, 0, 0))
    z = axis(schema, "Z", (0, 0, 1))
    require(len(schema.findall(".//ParameterName")) == 3)
    wrapper = child(x, "WorkpieceWorkpieceWrapper", "TMachineNode")
    work = child(wrapper, "Workpiece", "TWorkpieceHolderNode")
    tool = child(z, "Tool", "TToolHolderNode")
    for holder in (tool, work):
        require(one(schema, f".//SCType[@Type='{holder.get('Type')}']") is holder)
    require(all(shift(node) == ZERO for node in (schema, x, z, wrapper, work, tool)))
    return shift(y)


def compare_axis_y(ref, actual):
    try:
        expected = joint_offsets(ref, "axes")["Y"]
        require(isinstance(actual, (tuple, list)) and len(actual) == 3
                and all(type(v) in (float, int) and isfinite(v) for v in actual))
        delta = sub(actual, expected)
        require(all(isfinite(d) for d in delta))
    except OverflowError as exc:
        raise ValueError("REFERENCE_FORMAT") from exc
    matches = [abs(d) <= TOLERANCE for d in delta]
    return dict(units="mm", expected=list(expected), actual=list(actual), delta=list(delta),
                toleranceMm=TOLERANCE, componentMatches=matches, matches=all(matches))


def operation(matrix, key="T1", kind="TTranslateX", value="1"):
    return ET.SubElement(matrix, "SCType", ID=key, Type=kind, DefaultValue=value)


def synthetic():
    root = ET.Element("SCCollection")
    machine = ET.SubElement(root, "SCType", Type="AbstractMachine")
    schema = ET.SubElement(machine, "Schema")
    meta = ET.SubElement(schema, "SCType", ID="MechanismParameters", Type="String")
    ET.SubElement(meta, "SCType", ID="GenericMachine_Template", Type="String", DefaultValue=TEMPLATE)
    states = ET.SubElement(machine, "MachineStateParameters")

    def axis(parent, letter, sign):
        key = "Axis" + letter
        node = ET.SubElement(parent, "SCType", ID=key, Type="TMachineAxis")
        ET.SubElement(node, "AxisType", DefaultValue="Linear")
        ET.SubElement(node, "ParameterName", DefaultValue=key + "Pos")
        direction = ET.SubElement(node, "Direction")
        for a in "XYZ":
            ET.SubElement(direction, a, DefaultValue=sign if a == letter else "0")
        state = ET.SubElement(states, "SCType", Type="TMachineStateParameter", ID=key + "Pos")
        ET.SubElement(state, "Address", DefaultValue=letter)
        return node

    y = axis(schema, "Y", "-1")
    x = axis(y, "X", "-1")
    z = axis(schema, "Z", "1")
    wrapper = ET.SubElement(x, "SCType", ID="WorkpieceWorkpieceWrapper", Type="TMachineNode")
    work = ET.SubElement(wrapper, "SCType", ID="Workpiece", Type="TWorkpieceHolderNode")
    tool = ET.SubElement(z, "SCType", ID="Tool", Type="TToolHolderNode")
    return root, (schema, y, x, z, wrapper, work, tool)


def pinned_axis_y(raw):
    if sha256(raw).hexdigest() != DIGEST:
        raise ValueError("Unexpected reference fixture")
    return axis_y(ET.fromstring(raw))


def verify():
    data = json.loads((EXAMPLE / "reference-recheck.json").read_text(encoding="utf-8"))
    require(data["template"] == TEMPLATE and data["toleranceMm"] == TOLERANCE and data["xmlSha256"] == DIGEST)
    reports = {}
    ids = ["reference-mcp20", "rounded", "boundary", "lost-offset", "nonzero-boundary"]
    require([case["id"] for case in data["cases"]] == ids)
    for case in data["cases"]:
        key = case["id"]
        actual = pinned_axis_y(XML.read_bytes()) if key == ids[0] else case["actual"]
        result = compare_axis_y(case["referencePoints"], actual)
        # Only the rounded editor example gives decimal display deltas. All other cases are exact binary64.
        display_error = 3e-14 if key == "rounded" else 0
        if (result["expected"] != case["expected"] or result["actual"] != case["actual"]
                or result["componentMatches"] != case["componentMatches"]
                or result["matches"] != all(case["componentMatches"])
                or any(abs(a-b) > display_error for a, b in zip(result["delta"], case["delta"], strict=True))):
            raise ValueError(key)
        reports[key] = result
    return reports


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2, allow_nan=False))
