"""Verify read-only milling equipment inspection over MCP stdio."""

import argparse
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_step_facet_package_mcp import call, digest
from verify_step_import_mcp import stdio_session


TOOL = "inspect_milling_equipment"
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
        method, = [tool for tool in tools if tool["name"] == TOOL]
        schema = method["inputSchema"]
        if (set(schema["required"]) != {"path", "sourceSha256"}
                or set(schema["properties"]) != {"path", "sourceSha256"}
                or method["annotations"].get("readOnlyHint") is not True):
            raise ValueError("Unexpected equipment parameters or read-only annotation")
        for path in references:
            result = call(send, TOOL, dict(path=str(path), sourceSha256=SOURCE_SHA256))
            check_value(result, EXPECTED, path.name)
            check_files()
        bench = call(send, TOOL, dict(path=str(BENCH), sourceSha256=BENCH_PIN))
        check_value(bench, BENCH_EXPECTED, "bench")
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
    print(f"Verified read-only {TOOL}, {len(references)} reference XML(s) and 2 rejections")
