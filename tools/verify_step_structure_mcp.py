"""Verify read-only STEP assembly structure inspection over MCP stdio."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from step_pair import step_assembly
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_source_mcp import digest_file, unique_fields


INSPECT = "inspect_step_structure"
LIMIT = 4096
HEADER = (
    "ISO-10303-21;\nHEADER;\n"
    "FILE_DESCRIPTION(('private-description-marker'),'2;1');\n"
    "FILE_NAME('private-name-marker','2026-01-01T00:00:00',"
    "('private-author-marker'),('private-organization-marker'),'','','');\n"
    "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
)
FOOTER = "ENDSEC;\nEND-ISO-10303-21;\n"
HELPERS = (
    "#1=APPLICATION_CONTEXT('automotive design');",
    "#2=PRODUCT_DEFINITION_FORMATION('','',#4);",
    "#3=PRODUCT_DEFINITION_CONTEXT('part definition',#1,'design');",
    "#4=PRODUCT('private-product-marker','', '', (#5));",
    "#5=PRODUCT_CONTEXT('',#1,'mechanical');",
)


def definition(record_id, description="''"):
    return f"#{record_id}=PRODUCT_DEFINITION('',{description},#2,#3);"


def usage(record_id, parent, child, reference="$"):
    return (f"#{record_id}=NEXT_ASSEMBLY_USAGE_OCCURRENCE("
            f"'private-usage-marker','','',#{parent},#{child},{reference});")


def synthetic(*records):
    return (HEADER + "\n".join((*HELPERS, *records)) + "\n" + FOOTER).encode("ascii")


def expected_summary(digest, definitions, usages, rows):
    occurrences = [dict(path=list(path), definitionId=record_id, leaf=leaf)
                   for path, record_id, leaf in rows]
    return dict(schema="mm.step-structure/1", sourceSha256=digest, rootDefinitionId=rows[0][1],
                definitionCount=definitions, usageCount=usages,
                leafCount=sum(row["leaf"] for row in occurrences), occurrences=occurrences,
                units="unknown", converterRun=False, geometryChecked=False)


def inspect(send, source, digest, *, expected=None, error=None):
    reply = send("tools/call", dict(name=INSPECT, arguments=dict(path=str(source), sourceSha256=digest)))
    content = reply.get("content", [])
    if len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"{source.name}: expected a single MCP text result")
    payload = content[0]["text"]
    if "private-" in payload:
        raise ValueError(f"{source.name}: response exposed STEP source text or its path")
    if error is not None:
        if reply.get("isError") is not True or payload.rsplit(": ", 1)[-1] != error:
            raise ValueError(f"{source.name}: expected MCP error {error}")
        return
    if reply.get("isError"):
        raise ValueError(f"{source.name}: unexpected MCP error")
    summary = json.loads(payload, object_pairs_hook=unique_fields)
    if json.dumps(summary, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError(f"{source.name}: unexpected STEP structure")


def verify_fixtures(run_case):
    pair_rows = [((), 12, False), ((68,), 16, True), ((73,), 16, True)]
    twin_rows = [((), 80, False)]
    for top in (92, 97):
        twin_rows.extend((((top,), 12, False), ((top, 68), 16, True), ((top, 73), 16, True)))
    for unit in ("mm", "cm", "m"):
        run_case(f"Pair-{unit}", step_assembly(unit), (2, 2, pair_rows))
        for order in ("CD", "DC"):
            run_case(f"Twin-{order}-{unit}", step_assembly(unit, nested=True, reverse_root=order == "DC"),
                     (3, 4, twin_rows))


def verify_synthetic(run_case):
    # Three references to the same subassembly. Each leaf usage appears in
    # three distinct paths. Deliberately omit shape records for the new usage.
    twin = step_assembly(nested=True)
    extra = b"#105=NEXT_ASSEMBLY_USAGE_OCCURRENCE('E','E',$,#80,/* parent above */#12,$);\n"
    raw = twin.replace(b"#97=", extra + b"#97=")
    rows = [((), 80, False)]
    for top in (92, 105, 97):
        rows.extend((((top,), 12, False), ((top, 68), 16, True), ((top, 73), 16, True)))
    run_case("three pairs", raw, (3, 5, rows))

    definitions = (definition(10), definition(20, "$"), definition(30), definition(40))
    for root_order, nested_order in (((900, 600), (800, 700)), ((600, 900), (700, 800))):
        edges = [usage(edge, 10, 20) for edge in root_order]
        child_by_edge = {800: 30, 700: 40}
        edges.extend(usage(edge, 20, child_by_edge[edge], "'private-reference-marker'")
                     for edge in nested_order)
        rows = [((), 10, False)]
        for root_edge in root_order:
            rows.append(((root_edge,), 20, False))
            for nested_edge in nested_order:
                rows.append(((root_edge, nested_edge), child_by_edge[nested_edge], True))
        decoy = "/* #88=NEXT_ASSEMBLY_USAGE_OCCURRENCE('','','',#30,#10,$); */"
        run_case(f"nested {root_order[0]}", synthetic(*definitions, decoy, *edges), (4, 4, rows))
    run_case("single definition", synthetic(definition(10)), (1, 0, [((), 10, True)]))


def verify_errors(run_case):
    root = definition(10)
    child = definition(20)
    cases = (
        ("bad definition", "FORMAT", (root.replace("#2,#3", "'bad',#3"),)),
        ("bad usage", "FORMAT", (root, child, usage(90, 10, 20).replace(",#20,$", ",$"))),
        ("complex usage", "FORMAT",
         (root, child, "#90=(NEXT_ASSEMBLY_USAGE_OCCURRENCE('','','',#10,#20,$));")),
        ("zero record id", "FORMAT", (definition(0),)),
        ("zero endpoint id", "FORMAT", (root, usage(90, 10, 0))),
        ("duplicate definition", "DUPLICATE", (root, root)),
        ("duplicate helper", "DUPLICATE", (root, "#1=APPLICATION_CONTEXT('');")),
        ("duplicate usage", "DUPLICATE", (root, child, usage(90, 10, 20), usage(90, 10, 20))),
        ("non-definition endpoint", "REFERENCE", (root, usage(90, 10, 4))),
        ("wrong context", "REFERENCE", (root.replace("#2,#3", "#2,#4"),)),
        ("absent endpoint", "REFERENCE", (root, usage(90, 999, 10))),
        ("self cycle", "CYCLE", (root, usage(90, 10, 10))),
        ("disconnected cycle", "CYCLE", (root, child, definition(30), usage(90, 20, 30), usage(91, 30, 20))),
        ("zero roots", "ROOT", ()),
        ("multiple roots", "ROOT", (root, child)),
    )
    for name, suffix, records in cases:
        run_case(name, synthetic(*records), error=f"STEP_STRUCTURE_{suffix}")
    raw = synthetic(root)
    run_case("unterminated source", raw[:-len(FOOTER)], error="STEP_STRUCTURE_FORMAT")
    digest = sha256(raw).hexdigest()
    for name, invalid in (("uppercase", digest.upper()), ("short", digest[:-1]), ("non-hex", "g" + digest[1:])):
        run_case(name, raw, supplied_digest=invalid, error="STEP_DIGEST_FORMAT")
    run_case("different hash", raw, supplied_digest="0" * 64, error="STEP_DIGEST_MISMATCH")
    run_case("modified bytes", raw + b"\n", supplied_digest=digest, error="STEP_DIGEST_MISMATCH")


def verify_limits(run_case):
    base = synthetic(definition(10))
    # Five helpers and a definition, then enough inert records for the exact limit.
    padding = b"".join(b"#%d=DIRECTION('',(1.,0.,0.));\n" % i for i in range(11, 1_000_005))
    body = base[:-len(FOOTER)] + padding
    run_case("record limit", body + FOOTER.encode("ascii"), (1, 0, [((), 10, True)]))
    run_case("beyond record limit", body + b"#1000005=DIRECTION('',(1.,0.,0.));\n" + FOOTER.encode("ascii"),
             error="STEP_STRUCTURE_LIMIT")

    for depth in (32, 33):
        definitions = [definition(10 + index) for index in range(depth + 1)]
        edges = [usage(100 + index, 10 + index, 11 + index) for index in range(depth)]
        raw = synthetic(*definitions, *edges)
        if depth == 32:
            rows = [(tuple(range(100, 100 + index)), 10 + index, index == depth)
                    for index in range(depth + 1)]
            run_case("depth limit", raw, (depth + 1, depth, rows))
        else:
            run_case("beyond depth limit", raw, error="STEP_STRUCTURE_LIMIT")

    definitions = [definition(10 + index) for index in range(LIMIT)]
    edges = [usage(10000 + index, 10, 11 + index) for index in range(LIMIT - 1)]
    rows = [((), 10, False)] + [((10000 + index,), 11 + index, True) for index in range(LIMIT - 1)]
    run_case("definition and occurrence limits", synthetic(*definitions, *edges), (LIMIT, LIMIT - 1, rows))
    run_case("beyond definition limit", synthetic(*definitions, definition(10 + LIMIT), *edges),
             error="STEP_STRUCTURE_LIMIT")

    edges = [usage(10000 + index, 10, 20) for index in range(LIMIT)]
    run_case("beyond occurrence limit", synthetic(definition(10), definition(20), *edges),
             error="STEP_STRUCTURE_LIMIT")
    run_case("beyond usage limit",
             synthetic(definition(10), definition(20), *edges, usage(10000 + LIMIT, 10, 20)),
             error="STEP_STRUCTURE_LIMIT")


def verify_version(server, version, root):
    workdir = root / "STEP inputs"
    scratch = root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {}

    def check_paths():
        if set(root.rglob("*")) != {workdir, scratch, *sources}:
            raise ValueError(f"Version {version}: unexpected files or directories after STEP structure inspection")

    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == INSPECT]
        if tool.get("annotations", {}).get("readOnlyHint") is not True:
            raise ValueError("STEP structure inspection must advertise read-only behavior")
        schema = tool["inputSchema"]
        fields = {"path", "sourceSha256"}
        if (set(schema["required"]) != fields or set(schema["properties"]) != fields
                or any(schema["properties"][field]["type"] != "string" for field in fields)):
            raise ValueError(f"Unexpected {INSPECT} schema: {schema}")

        def run_case(name, raw, counts_and_rows=None, *, supplied_digest=None, error=None):
            source = workdir / f"private-file-marker {name}.step"
            source.write_bytes(raw)
            digest = sha256(raw).hexdigest()
            sources[source] = digest
            expected = expected_summary(digest, *counts_and_rows) if counts_and_rows is not None else None
            inspect(send, source, digest if supplied_digest is None else supplied_digest,
                    expected=expected, error=error)
            check_paths()

        verify_fixtures(run_case)
        verify_synthetic(run_case)
        verify_errors(run_case)
        verify_limits(run_case)

    check_paths()
    for source, digest in sources.items():
        if not source.is_file() or digest_file(source) != digest:
            raise ValueError(f"{source.name}: STEP inspection modified the input")
    print(version, len(sources), "STEP structure calls, digest, input order, limits and read-only behavior verified")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-step-structure-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
