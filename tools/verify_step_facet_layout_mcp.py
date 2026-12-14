"""Verify synthetic STEP facet packages through the static layout tools over MCP stdio."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from step_pair import step_assembly
from verify_step_facet_images_mcp import IDENTITY
from verify_step_facet_package_mcp import CREATE, MANIFEST, call, check_package, digest, occurrence_ids
from verify_step_facets_mcp import leaf_facets, synthetic_distinct
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_placements_mcp import SCALES, pair, synthetic, twin
from verify_step_source_mcp import unique_fields


PREVIEW = "preview_machine_layout"
INSPECT = "inspect_machine_layout"
CHECK = "check_milling_export"
TREE = [dict(id=node, parent=parent) for node, parent in
        (("Base", None), ("X", "Y"), ("Y", "Base"), ("Z", "Base"))]


def equal(actual, expected, label):
    if actual != expected:
        raise ValueError(f"{label}: expected {expected!r}, received {actual!r}")


def verify_files(manifest, raw, doc, mesh, pin):
    equal(manifest.read_bytes(), raw, "manifest bytes")
    equal(digest(raw), pin, "manifest SHA-256")
    equal(json.loads(raw, object_pairs_hook=unique_fields), doc, "manifest content")
    equal(set(manifest.parent.iterdir()), {manifest, *(manifest.parent / name for name in mesh)}, "package files")
    for name, data in mesh.items():
        path = manifest.parent / name
        if path.resolve(strict=True) != path or not path.is_file() or path.read_bytes() != data:
            raise ValueError(f"Incorrect OSD bytes for {name}")


def requests(doc, route):
    rows, placements, export, fixed = [], [], [], []
    model_hashes = {model["path"]: model["sha256"] for model in doc["models"]}
    leaves = [node for node in doc["nodes"] if node["model"] is not None]
    has_fixed = any(child for _, child in route)
    for node, (target, child) in zip(leaves, route, strict=True):
        key, model = node["id"], node["model"]
        rows.append(dict(nodeId=key, target=target, model=model))
        matrix = list(IDENTITY)
        matrix[11] = -400 if target == "Z" else 0
        placements.append(dict(nodeId=key, matrixRowMajor=matrix))
        fixed_id = None
        if child:
            fixed.append(key)
            fixed_id = target + "Part" + digest(key.encode("utf-8"))[:16].upper()
        export.append(dict(rows[-1], matrixRowMajor=matrix, sha256=model_hashes[model],
                           status="ok", ch="not_requested", image=f"Images/{fixed_id or target}.osd"))
        if has_fixed:
            export[-1]["fixedId"] = fixed_id
    bindings = [dict(nodeId=row["nodeId"], target=row["target"]) for row in rows]
    return rows, placements, export, bindings, fixed


def verify_layout(send, bundle, route, *, pin_override=None, corrupt=None, reverse=False, error=None):
    manifest, raw, doc, mesh = bundle
    pin = digest(raw)
    rows, placements, export, bindings, fixed = requests(doc, route)
    if reverse:
        bindings, placements, fixed = bindings[::-1], placements[::-1], fixed[::-1]
    args = dict(path=str(manifest), layout=dict(nodes=TREE, bindings=bindings,
                                               manifestSha256=pin if pin_override is None else pin_override))
    check_args = dict(args, poses=dict(units="mm", placements=placements))
    if fixed:
        check_args["fixedNodeIds"] = fixed
    status = {name: "OSD_DIGEST_MISMATCH" if name == corrupt else "ok" for name in mesh}
    expected_common = dict(units="mm", nodes=TREE, diagnostics=[])
    for tool, request in ((PREVIEW, args), (INSPECT, args), (CHECK, check_args)):
        verify_files(manifest, raw, doc, mesh, pin)
        result = call(send, tool, request, error)
        if error is not None:
            continue
        expected = dict(expected_common)
        if tool == PREVIEW:
            expected.update(schema="mm.layout-preview/1", assignments=rows, geometryChecked=False)
        elif tool == INSPECT:
            expected.update(schema="mm.layout-inspection/1", assemblyComplete=corrupt is None,
                            geometryChecked=corrupt is None, millimetresDeclared=True, chChecked=False,
                            kinematicsChecked=False, assignments=[dict(row, status=status[row["model"]])
                                                                   for row in rows])
            models = result.pop("models")
            for model, (name, data) in zip(models, mesh.items(), strict=True):
                summary = model.pop("mesh")
                equal(model, dict(path=name, status=status[name], ch="not_requested"), "inspected model")
                if name == corrupt:
                    equal(summary, None, "corrupt mesh")
                else:
                    # The 105-byte header, 129-byte Matrix, 5-byte Begin, and 1-byte End
                    # leave 52 bytes per triangle in the independent byte oracle.
                    equal(summary["vertices"], 3 * ((len(data) - 240) // 52), "vertex count")
                    equal(summary["matrixRowMajor"], list(IDENTITY), "OSD matrix")
        else:
            expected.update(schema="mm.milling-export-check/1", template="MillMachine_3d_Z_Tool_YX_Workpiece",
                            chChecked=False, kinematicsChecked=False, inputsAccepted=corrupt is None,
                            blockers=["MODEL_UNAVAILABLE"] if corrupt else [],
                            assignments=[dict(row, status=status[row["model"]]) for row in export])
        equal(result, expected, tool)
        verify_files(manifest, raw, doc, mesh, pin)


def verify_version(server, version, root):
    source_dir, scratch = root / "STEP inputs", root / "server temp"
    source_dir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources, outputs = {}, set()
    direct = [("Z", False), ("X", False)]
    fixed = [("Z", True)]

    with stdio_session(server, installation, source_dir, scratch) as send:
        def create(name, raw, scale, parts, route, placements=None, root_id=12, *, stale_source=None):
            source = source_dir / f"private-{name}.step"
            source.write_bytes(raw)
            pin = sources[source] = digest(raw)
            request = dict(path=str(source), sourceSha256=pin)
            before = set(scratch.rglob("*"))
            if stale_source is not None:
                for bad, code in ((stale_source, "STEP_DIGEST_MISMATCH"), (pin.upper(), "STEP_DIGEST_FORMAT")):
                    call(send, CREATE, dict(request, sourceSha256=bad), code)
                    equal(set(scratch.rglob("*")), before, "failed creation changed temp directory")
            report = call(send, CREATE, request)
            occurrences = parts if placements is None else [placement[0] for placement in placements]
            folder, mesh = check_package(report, scratch, pin, scale, root_id, occurrence_ids(occurrences), parts)
            manifest = folder / MANIFEST
            data = mesh.pop(MANIFEST)
            bundle = manifest, data, json.loads(data, object_pairs_hook=unique_fields), mesh
            if manifest.parent in outputs:
                raise ValueError("Package directory reused")
            outputs.add(manifest.parent)
            verify_layout(send, bundle, route)
            verify_layout(send, bundle, route, reverse=True)
            verify_layout(send, bundle, route, pin_override=pin, error="LAYOUT_MANIFEST_MISMATCH")
            return bundle

        for unit, scale in SCALES.items():
            create(f"Pair-{unit}", step_assembly(unit), scale, leaf_facets(pair(scale)), direct)
            twins = []
            for order, route in (("CD", direct + fixed * 2), ("DC", fixed * 2 + direct)):
                placements = twin(scale, order)
                bundle = create(f"Twin-{order}-{unit}", step_assembly(unit, nested=True, reverse_root=order == "DC"),
                                scale, leaf_facets(placements), route, placements, 80)
                twins.append((bundle, route))
            for (bundle, route), (other, _) in (twins, twins[::-1]):
                verify_layout(send, bundle, route, pin_override=digest(other[1]), error="LAYOUT_MANIFEST_MISMATCH")

            raw, placements = synthetic(scale, unit)
            create(f"shifted-{unit}", raw, scale, leaf_facets(placements, offset=300), direct, root_id=312)
            raw, parts = synthetic_distinct(scale, unit)
            bundle = create(f"distinct-{unit}", raw, scale, parts, direct + fixed)
            if unit == "mm":
                revised = create("distinct-added-LF", raw + b"\n", scale, parts, direct + fixed,
                                 stale_source=digest(raw))
                equal(revised[3], bundle[3], "source LF changed geometry")
                manifest, data, doc, mesh = bundle
                verify_layout(send, revised, direct + fixed, pin_override=digest(data),
                              error="LAYOUT_MANIFEST_MISMATCH")
                manifest.write_bytes(data + b"\n")
                modified = (manifest, data + b"\n", doc, mesh)
                verify_layout(send, modified, direct + fixed, pin_override=digest(data),
                              error="LAYOUT_MANIFEST_MISMATCH")
                verify_layout(send, modified, direct + fixed)
                manifest.write_bytes(data)

                name = "part-0001.osd"
                image = manifest.parent / name
                broken = mesh[name][:-1] + b"\xff"
                image.write_bytes(broken)
                verify_layout(send, (manifest, data, doc, dict(mesh, **{name: broken})), direct + fixed, corrupt=name)
                image.write_bytes(mesh[name])
                verify_layout(send, bundle, direct + fixed)

    if any(folder.exists() for folder in outputs) or any(path.is_file() for path in scratch.rglob("*")):
        raise ValueError("EOF left temporary STEP facet package files or directories")
    equal({path: digest(path.read_bytes()) for path in source_dir.iterdir()}, sources, "STEP source files")
    print(version, len(outputs), "STEP facet packages verified through layout preview, inspection, export check and EOF")


def main(server, version=None):
    with TemporaryDirectory(prefix="mm-step-facet-layout-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
