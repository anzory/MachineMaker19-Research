"""Verify read-only STEP assembly placement inspection over MCP stdio."""

import argparse
from hashlib import sha256
import json
from math import isclose, isfinite
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from step_pair import POINTS, step_assembly
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_source_mcp import digest_file, unique_fields


INSPECT = "inspect_step_placements"
SCALES = {"mm": 1, "cm": 10, "m": 1000}
IDENTITY = ((1, 0, 0), (0, 1, 0), (0, 0, 1))
TURN_Z = ((0, -1, 0), (1, 0, 0), (0, 0, 1))
TURN_X = ((1, 0, 0), (0, 0, -1), (0, 1, 0))


def expected_placement(path, definition, leaf, scale, rotation, translation, transform):
    matrix = [value for row, offset in zip(rotation, translation)
              for value in (*row, offset * scale)] + [0, 0, 0, 1]
    points = [tuple(value * scale for value in transform(*point)) for point in POINTS]
    return dict(path=list(path), definitionId=definition, leaf=leaf), matrix, points


def pair(scale):
    return [
        expected_placement((68,), 16, True, scale, IDENTITY, (10, 20, 30),
                           lambda x, y, z: (x + 10, y + 20, z + 30)),
        expected_placement((73,), 16, True, scale, TURN_Z, (-12, 8, 41),
                           lambda x, y, z: (-y - 12, x + 8, z + 41)),
    ]


def twin(scale, order):
    placements = []
    for top, label in zip((92, 97), order):
        if label == "C":
            placements.extend((
                expected_placement((top,), 12, False, scale, IDENTITY, (100, -50, 25),
                                   lambda x, y, z: (x + 100, y - 50, z + 25)),
                expected_placement((top, 68), 16, True, scale, IDENTITY, (110, -30, 55),
                                   lambda x, y, z: (x + 110, y - 30, z + 55)),
                expected_placement((top, 73), 16, True, scale, TURN_Z, (88, -42, 66),
                                   lambda x, y, z: (-y + 88, x - 42, z + 66)),
            ))
        else:
            placements.extend((
                expected_placement((top,), 12, False, scale, TURN_X, (-80, 120, 15),
                                   lambda x, y, z: (x - 80, -z + 120, y + 15)),
                expected_placement((top, 68), 16, True, scale, TURN_X, (-70, 90, 35),
                                   lambda x, y, z: (x - 70, -z + 90, y + 35)),
                expected_placement((top, 73), 16, True, scale, ((0, -1, 0), (0, 0, -1), (1, 0, 0)),
                                   (-92, 79, 23), lambda x, y, z: (-y - 92, -z + 79, x + 23)),
            ))
    return placements


def synthetic(scale, unit):
    raw = step_assembly(unit).decode("ascii")
    header, data = raw.split("\nDATA;\n")
    records, footer = data.split("\nENDSEC;\n")
    # Give the child its own rotated origin at (2, 3, 5), and place B
    # before A in DATA regardless of their IDs. Keep all references intact.
    records = (records.replace("#66=FACETED_BREP_SHAPE_REPRESENTATION('',(#21,",
                               "#66=FACETED_BREP_SHAPE_REPRESENTATION('',(#110,")
               .replace("ITEM_DEFINED_TRANSFORMATION('','',#21,", "ITEM_DEFINED_TRANSFORMATION('','',#110,"))
    rows = records.splitlines()
    b_usage = next(row for row in rows if row.startswith("#73="))
    rows.remove(b_usage)
    rows.insert(next(i for i, row in enumerate(rows) if row.startswith("#68=")), b_usage)
    rows.extend(("#109=CARTESIAN_POINT('',(2.,3.,5.));", "#110=AXIS2_PLACEMENT_3D('',#109,#19,#28);"))
    records = re.sub(r"'[^']*'", "''", "\n".join(rows))
    records = re.sub(r"#(\d+)", lambda match: f"#{300 + int(match[1])}", records)
    raw = (header + "\nDATA;\n" + records + "\nENDSEC;\n" + footer).encode("ascii")
    return raw, [
        expected_placement((373,), 316, True, scale, IDENTITY, (-14, 5, 36),
                           lambda x, y, z: (x - 14, y + 5, z + 36)),
        expected_placement((368,), 316, True, scale, ((0, 1, 0), (-1, 0, 0), (0, 0, 1)),
                           (7, 22, 25), lambda x, y, z: (y + 7, -x + 22, z + 25)),
    ]


def verify_errors(run_case):
    raw = step_assembly()
    nested = step_assembly(nested=True)
    extra = b"#105=NEXT_ASSEMBLY_USAGE_OCCURRENCE('E','E',$,#80,/* parent above */#12,$);\n"
    run_case("usage without shape", nested.replace(b"#97=", extra + b"#97="), error="STEP_PLACEMENT_LINK")
    run_case("ambiguous mapping", raw.replace(
        b"\nENDSEC;\nEND-ISO", b"\n#105=CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#76,#69);\nENDSEC;\nEND-ISO"),
        error="STEP_PLACEMENT_LINK")
    run_case("mismatched representation", raw.replace(b"#66,#30) ", b"#66,#66) ", 1),
             error="STEP_PLACEMENT_LINK")
    run_case("bad units", raw.replace(b".MILLI.", b".KILO."), error="STEP_PLACEMENT_UNITS")
    other = (b"#105=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.CENTI.,.METRE.));\n"
             b"#106=(GEOMETRIC_REPRESENTATION_CONTEXT(3) GLOBAL_UNIT_ASSIGNED_CONTEXT((#105,#6,#7)) "
             b"REPRESENTATION_CONTEXT('','3D'));\n")
    run_case("mixed units", raw.replace(b"#66=", other + b"#66=").replace(b"#65),#9);", b"#65),#106);"),
             error="STEP_PLACEMENT_UNITS")
    records = b"".join(b"#%d=DIRECTION('',(1.,0.,0.));\n" % i for i in range(1000, 201000))
    run_case("record cap", raw.replace(b"#68=", records + b"#68="), error="STEP_PLACEMENT_LIMIT")
    run_case("list cap", raw.replace(b"(#21,#25,#29)", b"(" + b"#21," * 500000 + b"#25)"),
             error="STEP_PLACEMENT_LIMIT")
    run_case("bad direction", raw.replace(b"#20=DIRECTION('',(1.0,0.0,0.0));",
                                          b"#20=DIRECTION('',(0.0,0.0,1.0));"), error="STEP_PLACEMENT_AXIS")
    run_case("truncated STEP", raw[:raw.rindex(b"ENDSEC;")], error="STEP_STRUCTURE_FORMAT")
    digest = sha256(raw).hexdigest()
    for name, invalid in (("uppercase", digest.upper()), ("short", digest[:-1]), ("non-hex", "g" + digest[1:])):
        run_case(name, raw, supplied_digest=invalid, error="STEP_DIGEST_FORMAT")
    run_case("different hash", raw, supplied_digest="0" * 64, error="STEP_DIGEST_MISMATCH")
    run_case("modified bytes", raw + b"\n", supplied_digest=digest, error="STEP_DIGEST_MISMATCH")


def inspect(send, source, digest, scale, placements, error):
    reply = send("tools/call", dict(name=INSPECT, arguments=dict(path=str(source), sourceSha256=digest)))
    content = reply.get("content", [])
    if len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"{source.name}: expected a single MCP text result")
    payload = content[0]["text"]
    if any(marker in payload for marker in ("private-", "MM09", "Wedge", "pair.step")):
        raise ValueError(f"{source.name}: response exposed STEP source text or its path")
    if error is not None:
        if reply.get("isError") is not True or payload.rsplit(": ", 1)[-1] != error:
            raise ValueError(f"{source.name}: expected MCP error {error}")
        return
    if reply.get("isError"):
        raise ValueError(f"{source.name}: unexpected MCP error")
    summary = json.loads(payload, object_pairs_hook=unique_fields)
    actual = summary.pop("placements")
    expected = dict(schema="mm.step-placements/1", sourceSha256=digest, units="mm",
                    sourceToMm=scale, converterRun=False, geometryChecked=False)
    if (summary != expected or type(summary["sourceToMm"]) not in (int, float)
            or summary["converterRun"] is not False or summary["geometryChecked"] is not False
            or not isinstance(actual, list) or len(actual) != len(placements)):
        raise ValueError(f"{source.name}: unexpected placement metadata or count")
    for entry, (metadata, expected_matrix, expected_points) in zip(actual, placements):
        matrix = entry.pop("matrix")
        if json.dumps(entry, sort_keys=True) != json.dumps(metadata, sort_keys=True):
            raise ValueError(f"{source.name}: expected placement for {metadata['path']}")
        if (not isinstance(matrix, list) or len(matrix) != 16
                or any(type(value) not in (int, float) or not isfinite(value) for value in matrix)
                or any(not isclose(value, target, rel_tol=1e-10, abs_tol=1e-9)
                       for value, target in zip(matrix, expected_matrix))):
            raise ValueError(f"{source.name}: incorrect matrix for {metadata['path']}")
        for point, expected_point in zip(POINTS, expected_points):
            homogeneous = tuple(coordinate * scale for coordinate in point) + (1,)
            transformed = [sum(matrix[start + index] * coordinate
                               for index, coordinate in enumerate(homogeneous))
                           for start in range(0, 16, 4)]
            if any(not isclose(value, target, rel_tol=1e-10, abs_tol=1e-9)
                   for value, target in zip(transformed, (*expected_point, 1))):
                raise ValueError(f"{source.name}: incorrectly transformed point for {metadata['path']}")


def verify_version(server, version, root):
    workdir = root / "STEP inputs"
    scratch = root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {}

    def check_paths():
        if set(root.rglob("*")) != {workdir, scratch, *sources}:
            raise ValueError(f"Version {version}: unexpected files or directories after STEP placement inspection")

    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == INSPECT]
        if tool.get("annotations", {}).get("readOnlyHint") is not True:
            raise ValueError("STEP placement inspection must advertise read-only behavior")
        schema = tool["inputSchema"]
        fields = {"path", "sourceSha256"}
        if (set(schema["required"]) != fields or set(schema["properties"]) != fields
                or any(schema["properties"][field]["type"] != "string" for field in fields)):
            raise ValueError(f"Unexpected {INSPECT} schema: {schema}")

        def run_case(name, raw, scale=None, placements=None, *, supplied_digest=None, error=None):
            source = workdir / f"private-file-marker {name}.step"
            source.write_bytes(raw)
            digest = sha256(raw).hexdigest()
            sources[source] = digest
            inspect(send, source, digest if supplied_digest is None else supplied_digest, scale, placements, error)
            check_paths()

        for unit, scale in SCALES.items():
            run_case(f"Pair-{unit}", step_assembly(unit), scale, pair(scale))
            for order in ("CD", "DC"):
                run_case(f"Twin-{order}-{unit}", step_assembly(unit, nested=True, reverse_root=order == "DC"),
                         scale, twin(scale, order))
            raw, placements = synthetic(scale, unit)
            run_case(f"changed child origin-{unit}", raw, scale, placements)
        verify_errors(run_case)

    check_paths()
    for source, digest in sources.items():
        if not source.is_file() or digest_file(source) != digest:
            raise ValueError(f"{source.name}: STEP inspection modified the input")
    print(version, len(sources), "STEP placement calls verified with matrices, transformed points and digest checks")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-step-placements-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
