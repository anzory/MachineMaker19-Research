"""Verify read-only metrics for synthetic faceted STEP assemblies over MCP stdio."""

import argparse
from math import isclose, sqrt
from pathlib import Path
from tempfile import TemporaryDirectory

from step_quad_box import BOX, box_sources
from verify_step_facet_package_mcp import call, digest
from verify_step_import_mcp import stdio_session
from verify_step_prism_mcp import PIN, SOURCE


TOOL = "inspect_step_facet_metrics"
PRISM_AREA = 167 + 11 * sqrt(74)
PRISM_OCCURRENCES = (
    (71, [11.0, 22.0, 33.0], [16.0, 29.0, 44.0]),
    (76, [-21.0, 9.0, 44.0], [-14.0, 14.0, 55.0]),
)
BOX_OCCURRENCES = (
    (68, [11.0, 22.0, 33.0], [16.0, 29.0, 44.0]),
    (73, [-21.0, 9.0, 44.0], [-14.0, 14.0, 55.0]),
)


def expected_parts(occurrences, solid, faces, triangles, area, volume, edges, boundary=0, inconsistent=0):
    return [
        dict(path=[path], definitionId=16, solidId=solid, faceCount=faces, triangleCount=triangles,
             minMm=minimum, maxMm=maximum, surfaceAreaMm2=area, signedVolumeMm3=volume,
             edgeCount=edges, boundaryEdgeCount=boundary, inconsistentEdgeCount=inconsistent,
             nonManifoldEdgeCount=0)
        for path, minimum, maximum in occurrences
    ]


def check_value(actual, expected, label):
    if isinstance(expected, dict):
        if type(actual) is not dict or actual.keys() != expected.keys():
            raise ValueError(f"{label}: expected exactly these fields: {list(expected)}")
        for key, value in expected.items():
            check_value(actual[key], value, f"{label}.{key}")
        return
    if isinstance(expected, list):
        if type(actual) is not list or len(actual) != len(expected):
            raise ValueError(f"{label}: expected a list of {len(expected)} items")
        for index, (item, value) in enumerate(zip(actual, expected)):
            check_value(item, value, f"{label}[{index}]")
        return
    if isinstance(expected, float):
        relative = 0 if "Mm[" in label else 1e-12
        matches = type(actual) in (int, float) and isclose(actual, expected, rel_tol=relative, abs_tol=1e-10)
    else:
        matches = type(actual) is type(expected) and actual == expected
    if not matches:
        raise ValueError(f"{label}: expected {expected!r}, received {actual!r}")


def replace_record(raw, record, replacement):
    if raw.count(record) != 1:
        raise ValueError(f"Expected one occurrence of {record!r} in the prism fixture")
    return raw.replace(record, replacement)


def verify(server, root):
    prism = SOURCE.read_bytes()
    box, crossed = box_sources()
    if digest(prism) != PIN or digest(box) != BOX:
        raise ValueError("Unexpected STEP fixture digest")

    # Keep the declared STEP entity while removing a cap from its face list.
    opened = replace_record(prism, b"#67=CLOSED_SHELL('',(#43,#48,#54,#60,#66));",
                            b"#67=CLOSED_SHELL('',(#48,#54,#60,#66));")
    flipped = replace_record(prism, b"#38=POLY_LOOP('',(#32,#34,#33));",
                             b"#38=POLY_LOOP('',(#32,#33,#34));")
    flipped = replace_record(flipped, b"#40=DIRECTION('',(0.0,0.0,-1.0));",
                             b"#40=DIRECTION('',(0.0,0.0,1.0));")
    shifted = replace_record(prism, b"(10.0,20.0,30.0)", b"(1000000000010.0,-999999999980.0,30.0)")
    shifted = replace_record(shifted, b"(-12.0,8.0,41.0)", b"(999999999988.0,-999999999992.0,41.0)")
    shifted_parts = [(path, [x + 1e12, y - 1e12, z], [u + 1e12, v - 1e12, w])
                     for path, (x, y, z), (u, v, w) in PRISM_OCCURRENCES]
    cm = replace_record(prism, b"SI_UNIT(.MILLI.,.METRE.)", b"SI_UNIT(.CENTI.,.METRE.)")
    cm_parts = [(path, [10 * x for x in low], [10 * x for x in high])
                for path, low, high in PRISM_OCCURRENCES]
    work, scratch = root / "source", root / "output"
    work.mkdir()
    scratch.mkdir()
    files = {
        work / f"{name}.step": raw
        for name, raw in (("prism", prism), ("box", box), ("crossed", crossed),
                          ("opened", opened), ("flipped", flipped), ("shifted", shifted), ("cm", cm))
    }
    for path, raw in files.items():
        path.write_bytes(raw)
    expected_entries = {work, scratch, *files}

    def check_files():
        if set(root.rglob("*")) != expected_entries or not work.is_dir() or not scratch.is_dir():
            raise ValueError("Metrics request changed the contents of the temporary workspace")
        for path, raw in files.items():
            if not path.is_file() or path.read_bytes() != raw:
                raise ValueError(f"Metrics request changed {path.name}")

    def inspect(name, parts=None, error=None, pin=None, scale=1):
        path = work / f"{name}.step"
        pin = digest(files[path]) if pin is None else pin
        result = call(send, TOOL, dict(path=str(path), sourceSha256=pin), error)
        if error is None:
            expected = dict(schema="mm.step-facet-metrics/1", sourceSha256=pin, units="mm",
                            sourceToMm=scale, frame="assembly-root", converterRun=False,
                            topologyChecked=False, triangleCount=sum(part["triangleCount"] for part in parts),
                            parts=parts)
            check_value(result, expected, name)
        check_files()

    with stdio_session(server, root / "absent", work, scratch) as send:
        tools = send("tools/list", {})["tools"]
        method, = [tool for tool in tools if tool["name"] == TOOL]
        schema = method["inputSchema"]
        if (set(schema["required"]) != {"path", "sourceSha256"}
                or set(schema["properties"]) != {"path", "sourceSha256"}
                or method["annotations"].get("readOnlyHint") is not True):
            raise ValueError("Unexpected metrics parameters or read-only annotation")
        inspect("prism", expected_parts(PRISM_OCCURRENCES, 68, 5, 8, PRISM_AREA, 192.5, 9))
        inspect("shifted", expected_parts(shifted_parts, 68, 5, 8, PRISM_AREA, 192.5, 9))
        inspect("cm", expected_parts(cm_parts, 68, 5, 8, 100 * PRISM_AREA, 192500.0, 9), scale=10)
        inspect("box", expected_parts(BOX_OCCURRENCES, 65, 6, 12, 334.0, 385.0, 12))
        inspect("crossed", error="STEP_FACET_PLANE")
        inspect("opened", expected_parts(PRISM_OCCURRENCES, 68, 4, 7, PRISM_AREA - 17.5, None, 9, boundary=3))
        inspect("flipped", expected_parts(PRISM_OCCURRENCES, 68, 5, 8, PRISM_AREA, None, 9, inconsistent=3))
        inspect("prism", error="STEP_DIGEST_MISMATCH", pin="0" * 64)
        print(f"{len(tools)} tools, read-only {TOOL}, 6 assemblies and 2 rejections")
    check_files()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    args = parser.parse_args()
    server = args.server.resolve(strict=True)
    with TemporaryDirectory(prefix="mm-step-metrics-") as directory:
        verify(server, Path(directory).resolve())
    print("Verified STEP facet metrics, invalid input handling and read-only behavior")
