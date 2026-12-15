"""Verify read-only STEP assembly facet inspection over MCP stdio."""

import argparse
from hashlib import sha256
import json
from math import isclose, isfinite
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from step_pair import FACES, POINTS, step_assembly
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_placements_mcp import SCALES, pair, synthetic, twin
from verify_step_source_mcp import digest_file, unique_fields


INSPECT = "inspect_step_facets"
FACE_IDS = (42, 49, 56, 63)
POINT_IDS = (32, 33, 34, 35)


def expected_part(path, definition, points, *, offset=0, face_order=range(4)):
    triangles = [
        dict(faceId=FACE_IDS[face] + offset,
             pointIds=[POINT_IDS[index] + offset for index in FACES[face]],
             points=[list(points[index]) for index in FACES[face]])
        for face in face_order
    ]
    return dict(path=list(path), definitionId=definition, solidId=65 + offset, triangles=triangles)


def leaf_facets(placements, offset=0):
    return [expected_part(entry["path"], entry["definitionId"], points, offset=offset)
            for entry, _, points in placements if entry["leaf"]]


def synthetic_distinct(scale, unit):
    """Append a distinct tetrahedron to Pair, retaining both original occurrences."""
    raw = step_assembly(unit).decode("ascii")
    header, data = raw.split("\nDATA;\n")
    records, footer = data.split("\nENDSEC;\n")
    rows = records.splitlines()
    clone_ids = set(range(14, 18)) | set(range(32, 68))
    vertices = {index + 100: (2 * x + 7, 2 * y - 11, 2 * z + 4)
                for index, (x, y, z) in zip(POINT_IDS, POINTS)}
    face_order = (3, 1, 0, 2)

    def clone_reference(match):
        index = int(match[1])
        return f"#{index + 100 if index in clone_ids else index}"

    for row in rows.copy():
        index = int(row.split("=", 1)[0][1:])
        if index not in clone_ids:
            continue
        new_id = index + 100
        if new_id in vertices:
            xyz = ",".join(f"{coordinate}." for coordinate in vertices[new_id])
            rows.append(f"#{new_id}=CARTESIAN_POINT('',({xyz}));")
        elif index == 64:
            face_refs = ",".join(f"#{FACE_IDS[face] + 100}" for face in face_order)
            rows.append(f"#164=CLOSED_SHELL('',({face_refs}));")
        else:
            rows.append(re.sub(r"#(\d+)", clone_reference, row).replace("Wedge", "Distinct"))

    rows[29] = rows[29].replace("(#21,#25,#29)", "(#21,#25,#29,#182)")
    rows.extend((
        "#181=CARTESIAN_POINT('',(45.,-8.,12.));",
        "#182=AXIS2_PLACEMENT_3D('',#181,#19,#28);",
        "#186=NEXT_ASSEMBLY_USAGE_OCCURRENCE('E','E','',#12,#116,$);",
        "#187=PRODUCT_DEFINITION_SHAPE('','',#186);",
        "#188=ITEM_DEFINED_TRANSFORMATION('','',#21,#182);",
        "#189=(REPRESENTATION_RELATIONSHIP('','',#166,#30) "
        "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#188) SHAPE_REPRESENTATION_RELATIONSHIP());",
        "#190=CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#189,#187);",
    ))
    raw = (header + "\nDATA;\n" + "\n".join(rows) + "\nENDSEC;\n" + footer).encode("ascii")
    points = [((45 - y) * scale, (x - 8) * scale, (z + 12) * scale) for x, y, z in vertices.values()]
    third = expected_part((186,), 116, points, offset=100, face_order=face_order)
    return raw, [*leaf_facets(pair(scale)), third]


def verify_limits(run_case):
    raw = step_assembly()
    extra = b"".join(b"#%d=PLANE('',#40);\n" % i for i in range(1000, 101000))
    run_case("record cap", raw.replace(b"#68=", extra + b"#68="), error="STEP_FACET_LIMIT")

    links = []
    expected = leaf_facets(pair(1))
    for i in range(1023):
        usage = 1000 + i * 4
        links.extend((
            f"#{usage}=NEXT_ASSEMBLY_USAGE_OCCURRENCE('','','',#12,#16,$);",
            f"#{usage+1}=PRODUCT_DEFINITION_SHAPE('','',#{usage});",
            f"#{usage+2}=(REPRESENTATION_RELATIONSHIP('','',#66,#30) "
            "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#70) SHAPE_REPRESENTATION_RELATIONSHIP());",
            f"#{usage+3}=CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{usage+2},#{usage+1});",
        ))
        expected.append(dict(expected[0], path=[usage]))
        if i >= 1021:
            data = raw.replace(b"\nENDSEC;\nEND-ISO", ("\n" + "\n".join(links) + "\nENDSEC;\nEND-ISO").encode("ascii"))
            if i == 1021:
                run_case("4096 triangles", data, 1, expected)
            else:
                run_case("4100 triangles", data, error="STEP_FACET_LIMIT")


def verify_errors(run_case):
    raw = step_assembly()
    cases = (
        ("missing solid", b"#21,#65),#9", b"#21,#999),#9", "LINK"),
        ("missing point", b"#32,#34,#33", b"#32,#34,#999", "LINK"),
        ("repeated point", b"#32,#34,#33", b"#32,#34,#32", "LINK"),
        ("wrong point type", b"#32,#34,#33", b"#32,#34,#19", "LINK"),
        ("wrong loop type", b"#37=FACE_OUTER_BOUND('',#36", b"#37=FACE_OUTER_BOUND('',#32", "LINK"),
        ("missing plane", b"#42=FACE_SURFACE('',(#37),#41", b"#42=FACE_SURFACE('',(#37),#999", "LINK"),
        ("repeated face", b"#42,#49,#56,#63", b"#42,#49,#56,#42", "LINK"),
        ("nonplanar quadrilateral", b"#32,#34,#33", b"#32,#34,#33,#35", "PLANE"),
        ("five vertices", b"#32,#34,#33", b"#32,#34,#33,#35,#18", "FORMAT"),
        ("false bound orientation", b"#37=FACE_OUTER_BOUND('',#36,.T.)",
         b"#37=FACE_OUTER_BOUND('',#36,.F.)", "FORMAT"),
        ("false face orientation", b"#42=FACE_SURFACE('',(#37),#41,.T.)",
         b"#42=FACE_SURFACE('',(#37),#41,.F.)", "FORMAT"),
        ("collapsed edge", b"#34=CARTESIAN_POINT('',(1.0,9.0,3.0))",
         b"#34=CARTESIAN_POINT('',(1.0,2.0,3.0))", "DEGENERATE"),
        ("collinear points", b"#34=CARTESIAN_POINT('',(1.0,9.0,3.0))",
         b"#34=CARTESIAN_POINT('',(3.0,2.0,3.0))", "DEGENERATE"),
        ("off plane", b"#40=AXIS2_PLACEMENT_3D('',#32", b"#40=AXIS2_PLACEMENT_3D('',#35", "PLANE"),
        ("reversed winding", b"#32,#34,#33", b"#32,#33,#34", "PLANE"),
    )
    for name, old, new, code in cases:
        if raw.count(old) != 1:
            raise ValueError(f"Fixture anchor for {name} must appear once")
        run_case(name, raw.replace(old, new), error=f"STEP_FACET_{code}")

    digest = sha256(raw).hexdigest()
    for name, invalid in (("uppercase hash", digest.upper()), ("short hash", digest[:-1]),
                          ("non-hex hash", "g" + digest[1:])):
        run_case(name, raw, supplied_digest=invalid, error="STEP_DIGEST_FORMAT")
    run_case("different hash", raw, supplied_digest="0" * 64, error="STEP_DIGEST_MISMATCH")
    run_case("modified bytes", raw + b"\n", supplied_digest=digest, error="STEP_DIGEST_MISMATCH")


def inspect(send, source, digest, scale, parts, error):
    reply = send("tools/call", dict(name=INSPECT, arguments=dict(path=str(source), sourceSha256=digest)))
    content = reply.get("content", [])
    if len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"{source.name}: expected a single MCP text result")
    payload = content[0]["text"]
    if any(marker in payload for marker in ("private-", "MM09", "Wedge", "Distinct", "pair.step")):
        raise ValueError(f"{source.name}: response exposed STEP source text or its path")
    if error is not None:
        if reply.get("isError") is not True or payload.rsplit(": ", 1)[-1] != error:
            raise ValueError(f"{source.name}: expected MCP error {error}, received {payload}")
        return
    if reply.get("isError"):
        raise ValueError(f"{source.name}: unexpected MCP error {payload}")

    summary = json.loads(payload, object_pairs_hook=unique_fields)
    actual_parts = summary.pop("parts")
    expected = dict(schema="mm.step-facets/1", sourceSha256=digest, units="mm", sourceToMm=scale,
                    frame="assembly-root", converterRun=False, topologyChecked=False,
                    triangleCount=sum(len(part["triangles"]) for part in parts))
    if (summary != expected or type(summary["sourceToMm"]) not in (int, float)
            or type(summary["triangleCount"]) is not int or summary["converterRun"] is not False
            or summary["topologyChecked"] is not False
            or not isinstance(actual_parts, list) or len(actual_parts) != len(parts)):
        raise ValueError(f"{source.name}: unexpected facet metadata or part count")

    for entry, target_part in zip(actual_parts, parts):
        triangles = entry["triangles"]
        target_triangles = target_part["triangles"]
        metadata = {field: value for field, value in target_part.items() if field != "triangles"}
        path = metadata["path"]
        actual_meta = {field: value for field, value in entry.items() if field != "triangles"}
        if (json.dumps(actual_meta, sort_keys=True) != json.dumps(metadata, sort_keys=True)
                or not isinstance(triangles, list) or len(triangles) != len(target_triangles)):
            raise ValueError(f"{source.name}: unexpected facet part or triangle count for {path}")
        for triangle, target in zip(triangles, target_triangles):
            points = triangle["points"]
            triangle_meta = {field: value for field, value in triangle.items() if field != "points"}
            expected_ids = dict(faceId=target["faceId"], pointIds=target["pointIds"])
            if (json.dumps(triangle_meta, sort_keys=True) != json.dumps(expected_ids, sort_keys=True)
                    or not isinstance(points, list) or len(points) != 3):
                raise ValueError(f"{source.name}: unexpected facet for {path} at face {target['faceId']}")
            for point, expected_point in zip(points, target["points"]):
                if (not isinstance(point, list) or len(point) != 3
                        or any(type(value) not in (int, float) or not isfinite(value) for value in point)
                        or any(not isclose(value, expected_value, rel_tol=1e-10, abs_tol=1e-9)
                               for value, expected_value in zip(point, expected_point))):
                    raise ValueError(f"{source.name}: incorrect coordinates for {path} at face {target['faceId']}")
    return actual_parts


def verify_version(server, version, root):
    workdir = root / "STEP inputs"
    scratch = root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {}

    def check_paths():
        if set(root.rglob("*")) != {workdir, scratch, *sources}:
            raise ValueError(f"Version {version}: unexpected files or directories after STEP facet inspection")

    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == INSPECT]
        if tool.get("annotations", {}).get("readOnlyHint") is not True:
            raise ValueError("STEP facet inspection must advertise read-only behavior")
        schema = tool["inputSchema"]
        fields = {"path", "sourceSha256"}
        if (set(schema["required"]) != fields or set(schema["properties"]) != fields
                or any(schema["properties"][field]["type"] != "string" for field in fields)):
            raise ValueError(f"Unexpected {INSPECT} schema: {schema}")

        def run_case(name, raw, scale=None, parts=None, *, supplied_digest=None, error=None):
            source = workdir / f"private-file-marker {name}.step"
            source.write_bytes(raw)
            digest = sha256(raw).hexdigest()
            sources[source] = digest
            inspect(send, source, digest if supplied_digest is None else supplied_digest, scale, parts, error)
            check_paths()

        for unit, scale in SCALES.items():
            run_case(f"Pair-{unit}", step_assembly(unit), scale, leaf_facets(pair(scale)))
            for order in ("CD", "DC"):
                run_case(f"Twin-{order}-{unit}", step_assembly(unit, nested=True, reverse_root=order == "DC"),
                         scale, leaf_facets(twin(scale, order)))
            raw, placements = synthetic(scale, unit)
            run_case(f"changed child origin-{unit}", raw, scale, leaf_facets(placements, offset=300))
            raw, parts = synthetic_distinct(scale, unit)
            run_case(f"distinct geometry-{unit}", raw, scale, parts)
        verify_errors(run_case)
        verify_limits(run_case)

    check_paths()
    for source, digest in sources.items():
        if not source.is_file() or digest_file(source) != digest:
            raise ValueError(f"{source.name}: STEP inspection modified the input")
    print(version, len(sources), "STEP facet calls verified with triangle coordinates and digest checks")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-step-facets-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
