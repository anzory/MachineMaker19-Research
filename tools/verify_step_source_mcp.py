"""Verify read-only STEP source inspection over MCP stdio."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from step_pair import step_assembly
from verify_step_import_mcp import VERSIONS, stdio_session


INSPECT = "inspect_step_source"
IMPORT_LIMIT = 4998
INSPECTION_LIMIT = 64 * 1024 * 1024
HEADER = (
    b"ISO-10303-21;\nHEADER;\n"
    b"FILE_DESCRIPTION(('synth-description-marker'),'2;1');\n"
    b"FILE_NAME('synth-name-marker.step','2026-01-01T00:00:00',"
    b"('synth-author-marker'),('synth-org-marker'),'','','');\n"
    b"FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
)
FOOTER = b"ENDSEC;\nEND-ISO-10303-21;\n"


def expected_summary(digest, size, counts, profile):
    if counts is None:
        part21 = dict(status="unrecognized", dataSections=0, entityRecords=0,
                      productRecords=0, assemblyUsageRecords=0)
    else:
        entities, products, usages = counts
        part21 = dict(status="recognized", dataSections=1, entityRecords=entities,
                      productRecords=products, assemblyUsageRecords=usages)
    blocker = None
    if size > IMPORT_LIMIT:
        blocker = "STEP_TOO_LARGE"
    elif profile is None:
        blocker = "STEP_FIXTURE_REQUIRED"
    return dict(schema="mm.step-source/1", sourceSha256=digest, size=size, profile=profile,
                importSupported=blocker is None, importBlocker=blocker, units="unknown",
                converterRun=False, part21=part21)


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON fields in STEP source response")
    return fields


def inspect(send, source, *, expected=None, error=None):
    reply = send("tools/call", dict(name=INSPECT, arguments=dict(path=str(source))))
    if len(reply.get("content", [])) != 1 or reply["content"][0].get("type") != "text":
        raise ValueError(f"{source.name}: expected a single MCP text result")
    payload = reply["content"][0]["text"]
    if any(marker in payload for marker in ("synth-description-marker", "synth-name-marker",
                                            "synth-author-marker", "synth-org-marker", "synth-product-marker")):
        raise ValueError(f"{source.name}: response exposed STEP source text")
    if error is not None:
        if reply.get("isError") is not True or payload.rsplit(": ", 1)[-1] != error:
            raise ValueError(f"{source.name}: expected MCP error {error}")
        return
    if reply.get("isError"):
        raise ValueError(f"{source.name}: unexpected MCP error")
    summary = json.loads(payload, object_pairs_hook=unique_fields)
    # Canonical JSON comparison also distinguishes booleans, integers and floats.
    if json.dumps(summary, sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError(f"{source.name}: STEP inspection did not match {expected}")


def synthetic_assembly(components, width):
    records = [b"#1=APPLICATION_CONTEXT('automotive design');",
               b"#2=PRODUCT_CONTEXT('',#1,'mechanical');",
               b"#3=PRODUCT('root','synth-product-marker','',(#2));"]
    for component in range(components):
        product = 4 + 3 * component
        records.extend(record.encode("ascii") for record in (
            f"#{product}=PRODUCT('p{component}','p{component}','',(#2));",
            f"#{product + 1}=NEXT_ASSEMBLY_USAGE_OCCURRENCE('u{component}','','',#3,#{product},$);",
            f"#{product + 2}=CARTESIAN_POINT('',({width * (component + 1)}.,0.,0.));",
        ))
    return HEADER + b"\n".join(records) + b"\n" + FOOTER


def digest_file(source):
    with source.open("rb") as stream:
        return sha256_stream(stream)


def sha256_stream(stream):
    digest = sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def verify_version(server, version, root):
    workdir = root / "STEP inputs"
    scratch = root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {}

    def run_case(send, name, raw, counts, profile=None):
        source = workdir / name
        source.write_bytes(raw)
        digest = sha256(raw).hexdigest()
        sources[source] = digest
        size = len(raw)
        if size > INSPECTION_LIMIT:
            inspect(send, source, error="STEP_TOO_LARGE")
        else:
            inspect(send, source, expected=expected_summary(digest, size, counts, profile))
        check_paths()

    def check_paths():
        if set(root.rglob("*")) != {workdir, scratch, *sources}:
            raise ValueError(f"Version {version}: unexpected files or directories after STEP inspection")

    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == INSPECT]
        if tool.get("annotations", {}).get("readOnlyHint") is not True:
            raise ValueError("STEP source inspection must advertise read-only behavior")
        schema = tool["inputSchema"]
        if (set(schema["required"]) != {"path"} or set(schema["properties"]) != {"path"}
                or schema["properties"]["path"]["type"] != "string"):
            raise ValueError(f"Unexpected {INSPECT} schema: {schema}")

        for unit_index, unit in enumerate(("mm", "cm", "m")):
            for assembly_index, assembly in enumerate(("Pair", "Twin-CD", "Twin-DC")):
                profile = f"{assembly}-{unit}"
                nested = assembly != "Pair"
                raw = step_assembly(unit, nested=nested, reverse_root=assembly == "Twin-DC")
                entities = sum(line.startswith(b"#") for line in raw.splitlines())
                counts = (entities, 3, 4) if nested else (entities, 2, 2)
                run_case(send, f"fixture {unit_index * 3 + assembly_index}.step", raw, counts, profile)

        pair = step_assembly()
        pair_entities = sum(line.startswith(b"#") for line in pair.splitlines())
        run_case(send, "Pair-mm.step", pair + b"\n", (pair_entities, 2, 2))

        for components, width in ((2, 11), (2, 37), (5, 37)):
            raw = synthetic_assembly(components, width)
            run_case(send, f"synthetic {components} x {width}.stp", raw,
                     (3 + 3 * components, 1 + components, components))

        decoys = (
            b"/* #99=PRODUCT('comment'); DATA; ENDSEC; */\n"
            b"#1=PRODUCT('It''s a decoy; #90=NEXT_ASSEMBLY_USAGE_OCCURRENCE(); "
            b"DATA; ENDSEC; /*','synth-product-marker','',());\n"
            b"#2=NEXT_ASSEMBLY_USAGE_OCCURRENCE('u','','',#1,#1,$);\n"
            b"#3=(NAMED_UNIT(*) LENGTH_UNIT() SI_UNIT(.MILLI.,.METRE.));\n"
        )
        run_case(send, "BOM and decoys.step", b"\xef\xbb\xbf" + HEADER + decoys + FOOTER, (3, 1, 1))

        record = b"#1=CARTESIAN_POINT('',(1.,2.,3.));\n"
        for name, raw in {
            "missing header": HEADER.replace(b"HEADER;\n", b"") + record + FOOTER,
            "missing schema": HEADER.replace(b"FILE_SCHEMA", b"FILE_NAME") + record + FOOTER,
            "missing terminator": HEADER + record + b"ENDSEC;\n",
            "trailing record": HEADER + record + FOOTER + record,
            "missing equals": HEADER + record + b"#2 PRODUCT('x');\n" + FOOTER,
            "missing parentheses": HEADER + record + b"#2=PRODUCT;\n" + FOOTER,
            "unterminated string": HEADER + record + b"#2=PRODUCT('x);\n" + FOOTER,
            "unterminated comment": HEADER + record + b"/*\n" + FOOTER,
        }.items():
            run_case(send, f"{name}.step", raw, None)

        for limit in (IMPORT_LIMIT, IMPORT_LIMIT + 1, INSPECTION_LIMIT, INSPECTION_LIMIT + 1):
            raw = HEADER + record + FOOTER
            run_case(send, f"{limit} bytes.step", raw.ljust(limit, b" "), (1, 0, 0))

        wrong_suffix = workdir / "wrong extension.txt"
        wrong_suffix.write_bytes(HEADER + record + FOOTER)
        sources[wrong_suffix] = sha256(HEADER + record + FOOTER).hexdigest()
        inspect(send, wrong_suffix, error="STEP_PATH")
        check_paths()

    check_paths()
    for source, digest in sources.items():
        if not source.is_file() or digest_file(source) != digest:
            raise ValueError(f"{source.name}: STEP inspection modified the input")
    print(version, "STEP source profiles, structural counts, byte limits and read-only behavior verified")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-step-source-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
