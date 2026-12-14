"""Verify synthetic STEP facet packages and their lifetime over MCP stdio."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from step_pair import step_assembly
from verify_step_facet_images_mcp import expected_osd, many_occurrences
from verify_step_facets_mcp import leaf_facets, synthetic_distinct, verify_errors
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_placements_mcp import SCALES, pair, synthetic, twin
from verify_step_source_mcp import unique_fields


CREATE = "create_step_facet_package"
CONFIRM = "confirm_step_units"
MANIFEST = "assembly.mm.json"


def digest(raw):
    return sha256(raw).hexdigest()


def call(send, tool, arguments, error=None):
    reply = send("tools/call", dict(name=tool, arguments=arguments))
    content = reply.get("content", [])
    if len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"{tool}: expected one MCP text result")
    payload = content[0]["text"]
    if any(marker in payload for marker in ("private-", "MM09", "Wedge", "Distinct", "pair.step")):
        raise ValueError(f"{tool}: response exposed STEP source text or its path")
    if error is not None:
        if reply.get("isError") is not True or payload.rsplit(": ", 1)[-1] != error:
            raise ValueError(f"{tool}: expected {error}, received {payload}")
        return None
    if reply.get("isError"):
        raise ValueError(f"{tool}: unexpected MCP error {payload}")
    return json.loads(payload, object_pairs_hook=unique_fields)


def expected_package(source_hash, root_definition, occurrences, parts):
    files, images, models, nodes, manifest_nodes = {}, [], [], [], []
    model_by_path = {}
    for index, part in enumerate(parts, 1):
        triangles = part["triangles"]
        name = f"part-{index:04d}.osd"
        raw = expected_osd(triangles)
        files[name] = raw
        model_by_path[tuple(part["path"])] = name
        models.append(dict(path=name, sha256=digest(raw), ch="not_requested"))
        images.append(dict(path=part["path"], definitionId=part["definitionId"], solidId=part["solidId"],
                           file=name, sha256=digest(raw), size=len(raw), triangleCount=len(triangles)))

    ids, child_counts = {}, {}
    for path, definition in [((), root_definition), *occurrences]:
        parent = None
        node_id = ""
        if path:
            parent_path = path[:-1]
            parent = ids[parent_path]
            index = child_counts.get(parent_path, 0)
            child_counts[parent_path] = index + 1
            node_id = f"{parent}/Items/{index}"
        ids[path] = node_id
        model = model_by_path.get(path)
        nodes.append(dict(path=list(path), nodeId=node_id, definitionId=definition, model=model))
        manifest_nodes.append(dict(id=node_id, parent=parent, name=None if path else source_hash, model=model))

    manifest = dict(schema="mm.assembly/1", units="mm", nodes=manifest_nodes, models=models, diagnostics=[])
    files[MANIFEST] = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
    return files, nodes, images


def check_package(report, scratch, source_hash, scale, root_definition, occurrences, parts):
    directory = Path(report["directory"])
    if (not directory.is_absolute() or scratch not in directory.parents
            or directory.resolve(strict=True) != directory or not directory.is_dir()):
        raise ValueError("Expected an absolute regular temporary package directory")
    files, nodes, images = expected_package(source_hash, root_definition, occurrences, parts)
    if {entry.name for entry in directory.iterdir()} != set(files):
        raise ValueError("Unexpected package files")
    for name, raw in files.items():
        path = directory / name
        if path.resolve(strict=True) != path or not path.is_file() or path.read_bytes() != raw:
            raise ValueError(f"Incorrect package bytes in {name}")
    expected = dict(schema="mm.step-facet-package/1", sourceSha256=source_hash, units="mm",
                    sourceToMm=scale, frame="assembly-root", converterRun=False, topologyChecked=False,
                    temporary=True, directory=str(directory), manifestPath=str(directory / MANIFEST),
                    manifestSha256=digest(files[MANIFEST]), nodes=nodes,
                    triangleCount=sum(image["triangleCount"] for image in images), images=images)
    if type(report["sourceToMm"]) not in (int, float) or report["sourceToMm"] != scale:
        raise ValueError("Unexpected STEP unit scale")
    if json.dumps(dict(report, sourceToMm=scale), sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("Unexpected STEP facet package metadata")
    return directory, files


def occurrence_ids(entries):
    return [(tuple(entry["path"]), entry["definitionId"]) for entry in entries]


def verify_version(server, version, root):
    workdir = root / "STEP inputs"
    scratch = root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources, outputs = {}, []

    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == CREATE]
        schema = tool["inputSchema"]
        fields = {"path", "sourceSha256"}
        if (tool.get("annotations", {}).get("readOnlyHint") is not False
                or set(schema["required"]) != fields or set(schema["properties"]) != fields
                or any(schema["properties"][field]["type"] != "string" for field in fields)):
            raise ValueError(f"Unexpected {CREATE} schema or annotations")

        def run_case(name, raw, scale=None, parts=None, *,
                     root_definition=12, occurrences=None, supplied_digest=None, error=None):
            source = workdir / f"private-file-marker {name}.step"
            source.write_bytes(raw)
            sources[source] = raw
            source_hash = digest(raw)
            arguments = dict(path=str(source), sourceSha256=source_hash if supplied_digest is None else supplied_digest)
            before = set(root.rglob("*"))
            report = call(send, CREATE, arguments, error)
            after = set(root.rglob("*"))
            if source.read_bytes() != raw:
                raise ValueError(f"{name}: STEP input changed during package creation")
            if report is None:
                if after != before:
                    raise ValueError(f"{name}: failed request changed the filesystem")
                return None
            directory, files = check_package(report, scratch, source_hash, scale, root_definition,
                                             occurrence_ids(parts) if occurrences is None else occurrences, parts)
            new_paths = {directory, *directory.iterdir()}
            new_paths.update(parent for parent in directory.parents if scratch in parent.parents)
            if directory in before or after != before | new_paths:
                raise ValueError(f"{name}: output reused a directory or wrote unexpected paths")
            outputs.append(directory)
            return report, files

        for unit, scale in SCALES.items():
            run_case(f"Pair-{unit}", step_assembly(unit), scale, leaf_facets(pair(scale)))
            for order in ("CD", "DC"):
                placements = twin(scale, order)
                run_case(f"Twin-{order}-{unit}", step_assembly(unit, nested=True, reverse_root=order == "DC"),
                         scale, leaf_facets(placements), root_definition=80,
                         occurrences=occurrence_ids(entry for entry, _, _ in placements))
            raw, placements = synthetic(scale, unit)
            run_case(f"shifted-{unit}", raw, scale, leaf_facets(placements, offset=300), root_definition=312)
            raw, parts = synthetic_distinct(scale, unit)
            run_case(f"distinct-{unit}", raw, scale, parts)

        raw = step_assembly()
        parts = leaf_facets(pair(1))
        original, original_files = run_case("original bytes", raw, 1, parts)
        lf, lf_files = run_case("appended LF", raw + b"\n", 1, parts)
        if (original["sourceSha256"] == lf["sourceSha256"] or original["manifestSha256"] == lf["manifestSha256"]
                or original["images"] != lf["images"]
                or original_files[MANIFEST].replace(original["sourceSha256"].encode("ascii"),
                                                     lf["sourceSha256"].encode("ascii"), 1) != lf_files[MANIFEST]):
            raise ValueError("Appending LF must change source and manifest hashes while preserving model bytes")

        verify_errors(run_case)
        translation = b"(10.0,20.0,30.0)"
        run_case("precision", raw.replace(translation, b"(1000000.1,20.0,30.0)"), error="STEP_FACET_PRECISION")
        large, large_parts = many_occurrences(256)
        run_case("256 models", large, 1, large_parts)
        oversized, _ = many_occurrences(257)
        run_case("257 models", oversized, error="STEP_FACET_LIMIT")
        for index in range(len(outputs), 64):
            run_case(f"repeated Pair {index + 1}", raw, 1, parts)
        run_case("65th package", raw, error="STEP_FACET_LIMIT")

        before = set(scratch.rglob("*"))
        manifest = Path(original["manifestPath"])
        call(send, CONFIRM, dict(path=str(manifest), manifestSha256=original["manifestSha256"], units="mm"),
             "STEP_IMPORT_REQUIRED")
        if set(scratch.rglob("*")) != before or any(
                (manifest.parent / name).read_bytes() != data for name, data in original_files.items()):
            raise ValueError("Native confirmation rejection changed the facet package or temporary paths")

        # Replace the manifest with a different file of identical bytes.
        displaced = root / "displaced original manifest"
        manifest.rename(displaced)
        manifest.write_bytes(original_files[MANIFEST])
        edited = Path(lf["manifestPath"])
        edited_bytes = lf_files[MANIFEST] + b"\n"
        edited.write_bytes(edited_bytes)

    kept = {manifest: original_files[MANIFEST], displaced: original_files[MANIFEST], edited: edited_bytes}
    for path, data in kept.items():
        if not path.is_file() or path.read_bytes() != data:
            raise ValueError(f"EOF removed or changed a replaced, moved, or edited file: {path.name}")
    for directory in outputs:
        expected = {path for path in kept if path.parent == directory}
        if expected and set(directory.iterdir()) == expected:
            continue
        if directory.exists():
            raise ValueError("EOF left unchanged package files or directories")
    if set(workdir.iterdir()) != set(sources) or any(path.read_bytes() != raw for path, raw in sources.items()):
        raise ValueError("STEP facet package creation changed the input directory")
    print(version, len(outputs), "STEP facet packages verified with byte oracles and EOF cleanup")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-step-facet-package-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
