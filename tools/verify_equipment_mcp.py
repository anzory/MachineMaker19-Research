"""Verify read-only milling equipment inspection and SINO poses over MCP stdio."""

import argparse
from functools import reduce
from math import cos, isclose, radians, sin
from pathlib import Path
from tempfile import TemporaryDirectory

from equipment_matrices import _multiply
from verify_step_facet_package_mcp import call, digest
from verify_step_import_mcp import stdio_session


TOOL = "inspect_milling_equipment"
PREVIEW = "preview_milling_equipment"
SOURCE_SIZE = 10706
SOURCE_SHA256 = "ac60782147f4b4b27e1be7a6bc6e314e48aa7eae9cc99cdc0375f04d0a5dfd71"
SELECTOR = "Schema/AxisY/AxisX/ConnectorBlock1/CNC320R_2_SelectorBlock"
ACTIVE = "BaseMachineEquipment2"
SYNTHETIC_XML = b'<?xml version="1.0"?><SyntheticEquipment />\n'
BENCH = Path(__file__).resolve().parents[1] / "contracts/equipment/bench.xml"
BENCH_PIN = "23300f5d11225e63076469400ef57dd793ffb574951851fec2a46a30e864e31c"


def translation(x, y, z):
    return [1.0, 0.0, 0.0, x,
            0.0, 1.0, 0.0, y,
            0.0, 0.0, 1.0, z,
            0.0, 0.0, 0.0, 1.0]


def quarter_turn_y(sine):
    return [0.0, 0.0, sine, 0.0,
            0.0, 1.0, 0.0, 0.0,
            -sine, 0.0, 0.0, 0.0,
            0.0, 0.0, 0.0, 1.0]


EXPECTED = dict(
    schema="mm.milling-equipment/1",
    units="mm", frame="xml-local", source="SINO SVB1160",
    sourceSha256=SOURCE_SHA256,
    activeNode=ACTIVE,
    selectorPath=SELECTOR,
    outputs=[
        dict(path="Schema/AxisY/AxisX/SimpleWorkpieceWrapper0/Workpiece0",
             caption="Workpiece", axisId="AxisX", wrapperMatrix=translation(-580, -310, -777)),
        dict(path=f"{SELECTOR}/{ACTIVE}/AxisA1/SimpleWorkpieceWrapper/Workpiece",
             caption="Workpiece", axisId="AxisA1", wrapperMatrix=quarter_turn_y(1)),
    ],
    connectorMatrix=translation(-100, 100, 0),
    transformDataMatrix=translation(-40, -410, -567),
    axisMatrix=quarter_turn_y(-1),
    axisScale=-1,
    machineCoreRun=False,
    camVerified=False,
    motionChecked=False,
    editorVerified=False,
    chChecked=False,
)

BENCH_EXPECTED = dict(
    EXPECTED, sourceSha256=BENCH_PIN, source="bench",
    selectorPath="Schema/SlideY/SlideX/Seat/Choice", activeNode="Module",
    connectorMatrix=translation(12, -5, 0), transformDataMatrix=translation(4, -6, 9),
    outputs=[
        dict(path="Schema/SlideY/SlideX/Table/PartA", caption="Part", axisId="SlideX",
             wrapperMatrix=translation(0, 0, 23)),
        dict(path="Schema/SlideY/SlideX/Seat/Choice/Module/Tilt/Face/PartB", caption="Part",
             axisId="Tilt", wrapperMatrix=quarter_turn_y(1)),
    ],
)


def branches(snapshot, empty):
    selector = snapshot["selectorPath"]
    module = snapshot["activeNode"]
    table, face = (output["path"] for output in snapshot["outputs"])
    return [
        dict(id=empty, path=f"{selector}/{empty}", outputPaths=[table]),
        dict(id=module, path=f"{selector}/{module}", outputPaths=[table, face]),
    ]


EXPECTED["branches"] = branches(EXPECTED, "Base0")
BENCH_EXPECTED["branches"] = branches(BENCH_EXPECTED, "Empty")


def check_value(actual, expected, label):
    if isinstance(expected, dict):
        if not isinstance(actual, dict) or not expected.keys() <= actual.keys():
            raise ValueError(f"{label}: expected at least these fields: {list(expected)}")
        for key, value in expected.items():
            check_value(actual[key], value, f"{label}.{key}")
        return
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            raise ValueError(f"{label}: expected a list of {len(expected)} items")
        for index, (item, value) in enumerate(zip(actual, expected)):
            check_value(item, value, f"{label}[{index}]")
        return
    if type(expected) in (int, float):
        matches = type(actual) in (int, float) and isclose(actual, expected, rel_tol=0, abs_tol=1e-10)
    else:
        matches = type(actual) is type(expected) and actual == expected
    if not matches:
        raise ValueError(f"{label}: expected {expected!r}, received {actual!r}")


def check_sino_points(snapshot):
    """Compare local XML matrices against anzory's CAM 20.4.1 observations (7720830321)."""
    slides = translation(580, 310, 0)
    table, face = snapshot["outputs"]

    def check(frame, center, point, label):
        check_value(list(frame[3:12:4]), center, label + ".center")
        p = _multiply(frame, translation(10, 30, 40))
        check_value(list(p[3:12:4]), point, label + ".P")

    check(_multiply(slides, table["wrapperMatrix"]), [0, 0, -777], [10, 30, -737], "Workpiece0")
    for angle, expected in [(0, [450, 30, -527]), (90, [450, -40, -537])]:
        a = radians(snapshot["axisScale"] * angle)
        rotation = [cos(a), -sin(a), 0, 0,
                    sin(a), cos(a), 0, 0,
                    0, 0, 1, 0,
                    0, 0, 0, 1]
        # Stock SINO T0 references TransformData. Apply that translation exactly once.
        frame = reduce(_multiply, (slides, snapshot["connectorMatrix"], snapshot["transformDataMatrix"],
                                   snapshot["axisMatrix"], rotation, face["wrapperMatrix"]))
        check(frame, [440, 0, -567], expected, f"Workpiece A={angle}")


def check_sino_preview(send, path):
    """Use a direct rotation about +X, independent of the server's local matrix chain."""
    table, face = EXPECTED["branches"][1]["outputPaths"]
    common = dict(path=str(path), sourceSha256=SOURCE_SHA256, pointMm=[10, 30, 40])
    xy = dict(xMm=-500, yMm=-200)
    xya = dict(xy, aDeg=37)
    attached = dict(common, axes=xya)
    detached = dict(common, activeNode="Base0", axes=xy)

    def pose(args, output, branch, angle, matrix, point):
        response = call(send, PREVIEW, dict(args, outputPath=output))
        check_value(response, dict(
            schema="mm.milling-equipment-preview/1", sourceSha256=SOURCE_SHA256,
            frame="Base", units="mm", activeNode=branch, outputPath=output,
            axes=dict(xy, aDeg=angle), matrix=matrix, pointMm=[10, 30, 40],
            pointInBaseMm=point, machineCoreRun=False, camVerified=False,
            motionChecked=False, chChecked=False,
        ), f"{branch}/{output}")

    # At these slide settings the table moves (-80, -110, 0) mm from Home.
    fixed = translation(-80, -110, -777)
    pose(detached, table, "Base0", None, fixed, [-70, -80, -737])
    pose(dict(attached, activeNode=ACTIVE), table, ACTIVE, 37, fixed, [-70, -80, -737])
    c, s = cos(radians(37)), sin(radians(37))
    rotary = [1, 0, 0, 360, 0, c, -s, -110, 0, s, c, -567, 0, 0, 0, 1]
    pose(attached, face, ACTIVE, 37, rotary, [370, -110 + 30*c - 40*s, -567 + 30*s + 40*c])
    call(send, PREVIEW, dict(detached, outputPath=face), "EQUIPMENT_OUTPUT_INACTIVE")
    call(send, PREVIEW, dict(detached, outputPath=table, axes=xya), "EQUIPMENT_AXIS_INACTIVE")


def check_tools(tools):
    base = {"path", "sourceSha256"}
    for name, required, optional in (
        (TOOL, base, set()),
        (PREVIEW, base | {"outputPath", "pointMm"}, {"axes", "activeNode"}),
    ):
        method, = [tool for tool in tools if tool["name"] == name]
        schema = method["inputSchema"]
        if (set(schema["required"]) != required or set(schema["properties"]) != required | optional
                or method["annotations"].get("readOnlyHint") is not True):
            raise ValueError(f"{name}: unexpected parameters or read-only annotation")


def read_reference(path):
    if not path.is_file() or path.suffix.lower() != ".xml" or path.stat().st_size != SOURCE_SIZE:
        raise ValueError(f"{path}: expected an XML file of {SOURCE_SIZE} bytes")
    with path.open("rb") as source:
        raw = source.read(SOURCE_SIZE + 1)
    if len(raw) != SOURCE_SIZE or digest(raw) != SOURCE_SHA256:
        raise ValueError(f"{path}: unexpected equipment source digest")
    return raw


def verify(server, root, references):
    work, scratch = root / "source", root / "output"
    work.mkdir()
    scratch.mkdir()
    synthetic = work / "synthetic-equipment.xml"
    synthetic.write_bytes(SYNTHETIC_XML)
    expected_entries = {work, scratch, synthetic}

    def check_files():
        if digest(BENCH.read_bytes()) != BENCH_PIN:
            raise ValueError("Unexpected bench XML digest")
        if set(root.rglob("*")) != expected_entries or not work.is_dir() or not scratch.is_dir():
            raise ValueError("Equipment request changed the contents of the temporary workspace")
        if not synthetic.is_file() or synthetic.read_bytes() != SYNTHETIC_XML:
            raise ValueError("Equipment request changed the synthetic XML")
        for path in references:
            read_reference(path)

    check_files()
    with stdio_session(server, root / "absent", work, scratch) as send:
        tools = send("tools/list", {})["tools"]
        check_tools(tools)
        for path in references:
            result = call(send, TOOL, dict(path=str(path), sourceSha256=SOURCE_SHA256))
            check_value(result, EXPECTED, path.name)
            check_sino_points(result)
            check_files()
            check_sino_preview(send, path)
            check_files()
        bench = call(send, TOOL, dict(path=str(BENCH), sourceSha256=BENCH_PIN))
        check_value(bench, BENCH_EXPECTED, "bench")
        check_files()
        call(send, PREVIEW, dict(path=str(BENCH), sourceSha256=BENCH_PIN,
                                 outputPath=BENCH_EXPECTED["outputs"][0]["path"], pointMm=[10, 30, 40]),
             "EQUIPMENT_PREVIEW_UNSUPPORTED")
        check_files()
        call(send, TOOL, dict(path=str(BENCH), sourceSha256="0" * 64),
             "EQUIPMENT_DIGEST_MISMATCH")
        check_files()
        call(send, TOOL, dict(path=str(synthetic), sourceSha256=digest(SYNTHETIC_XML)),
             "EQUIPMENT_SOURCE_UNSUPPORTED")
        check_files()
        print(f"{len(tools)} tools, verified bench and {len(references)} installed XML snapshots")
    check_files()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path, help="Path to the MCP server DLL")
    parser.add_argument("reference", type=Path, nargs="*", help="Optional path to a pinned equipment XML")
    args = parser.parse_args()
    server = args.server.resolve(strict=True)
    references = [path.resolve(strict=True) for path in args.reference]
    for path in references:
        read_reference(path)
    with TemporaryDirectory(prefix="mm-equipment-") as directory:
        verify(server, Path(directory).resolve(), references)
    print(f"Verified both schemas, bench, {len(references)} SINO XML(s), "
          f"{3 * len(references)} poses and {3 + 2 * len(references)} rejections")
