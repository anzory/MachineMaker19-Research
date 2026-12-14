"""Verify read-only STEP geometry inspection and session ownership over MCP stdio."""
import argparse
import json
import os
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from step_confirmation import digest
from step_pair import POINTS, step_assembly
from verify_fixed_transfer import snapshot
from verify_layout import compare
from verify_step_confirmation_mcp import confirm
from verify_step_fixed_pin import call
from verify_step_import import summary_object
from verify_step_import_mcp import VERSIONS, import_step, read_package, stdio_session
from verify_step_mcp_units import PINS
from verify_step_nested import check_tree, controls, identify
from verify_step_pair import primitives, transform
from verify_step_units import SCALES, measure


INSPECT = "inspect_step_geometry"


def inventory(root):
    return snapshot(root), {p.relative_to(root) for p in root.rglob("*")}


def expected_geometry(receipt, manifest, models, version, order, scale):
    leaves = [node for node in manifest["nodes"] if node["model"] is not None]
    if len(leaves) != len(models) or {node["model"] for node in leaves} != set(models):
        raise ValueError(f"{order}: expected one OSD per occurrence")
    _, _, pair_counts, twin_counts = VERSIONS[version]
    labels = {}
    occurrences = []
    for index, node in enumerate(leaves):
        name = node["model"]
        mesh = models[name]
        surface, lines, _ = primitives(mesh)
        if order == "Pair":
            measure(mesh, index, scale)
            corners = [tuple(scale * c for c in transform(p, index)) for p in POINTS]
            counts = pair_counts[1:3]
        else:
            label, _, _ = identify(mesh, scale)
            labels[node["id"]] = label
            corners = controls(label, scale)
            counts = twin_counts
        if (len(surface), len(lines)) != counts:
            raise ValueError(f"{order} {name}: unexpected primitive vertex counts")

        points = sorted(set(surface + lines))
        low = list(map(min, zip(*corners)))
        high = list(map(max, zip(*corners)))
        if list(map(min, zip(*points))) != low or list(map(max, zip(*points))) != high:
            raise ValueError(f"{order} {name}: decoded vertices disagree with STEP bounds")
        occurrences.append(dict(nodeId=node["id"], model=name, sha256=digest(mesh),
                                surfaceVertices=len(surface), lineVertices=len(lines),
                                min=low, max=high, extent=[b - a for a, b in zip(low, high, strict=True)],
                                points=[list(p) for p in points]))

    if order != "Pair":
        check_tree(manifest["nodes"], labels)
        if list(labels.values()) != [parent + leaf for parent in order for leaf in "AB"]:
            raise ValueError(f"{order}: unexpected manifest occurrence order")
    return dict(schema="mm.step-geometry/1", sourceSha256=receipt["sourceSha256"],
                manifestSha256=receipt["manifestSha256"], frame="osd-local", units="unknown",
                occurrences=occurrences, camVerified=False, motionChecked=False, chChecked=False)


def inspect(send, arguments, expected):
    reply = send("tools/call", dict(name=INSPECT, arguments=arguments))
    content = reply["content"]
    if reply.get("isError") or len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"Unexpected geometry response: {str(content)[:160]}")
    actual = json.loads(content[0]["text"], object_pairs_hook=summary_object)
    if not isinstance(actual.get("occurrences"), list):
        raise ValueError("Missing geometry occurrences")
    for wanted, received in zip(expected["occurrences"], actual["occurrences"], strict=True):
        # JSON may represent an integral coordinate as either 1 or 1.0.
        for key in ("min", "max", "extent", "points"):
            vectors = received[key] if key == "points" else [received[key]]
            if not isinstance(vectors, list) or any(
                    not isinstance(vector, list) or len(vector) != 3
                    or any(type(c) not in (int, float) for c in vector) for vector in vectors):
                raise ValueError(f"{wanted['nodeId']}: invalid coordinates in {key}")
            if received[key] != wanted[key]:
                raise ValueError(f"{wanted['nodeId']}: incorrect coordinates in {key}")
            received[key] = wanted[key]
    compare(expected, actual)


def unchanged(root, before):
    if inventory(root) != before:
        raise ValueError("Geometry inspection changed package bytes or filesystem inventory")


def rejection_checks(send, root, arguments, expected, stale_pin, model_path, copied, confirmed):
    before = inventory(root)
    pin = arguments["manifestSha256"]
    for bad in (pin.upper(), pin[:-1], "g" + pin[1:]):
        call(send, INSPECT, dict(arguments, manifestSha256=bad), "STEP_DIGEST_FORMAT")
    for old in (stale_pin, confirmed[1]):
        call(send, INSPECT, dict(arguments, manifestSha256=old), "STEP_MANIFEST_MISMATCH")
    call(send, INSPECT, dict(arguments, path=str(copied)), "STEP_IMPORT_REQUIRED")
    call(send, INSPECT, dict(path=str(confirmed[0]), manifestSha256=confirmed[1]), "STEP_IMPORT_REQUIRED")
    inspect(send, arguments, expected)
    unchanged(root, before)

    original = model_path.read_bytes()
    model_path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    try:
        tampered = inventory(root)
        call(send, INSPECT, arguments, "OSD_DIGEST_MISMATCH")
        unchanged(root, tampered)
    finally:
        model_path.write_bytes(original)
    inspect(send, arguments, expected)
    unchanged(root, before)

    extra = Path(arguments["path"]).with_name("extra.txt")
    with extra.open("xb") as stream:
        stream.write(b"unexpected file\n")
    try:
        tampered = inventory(root)
        call(send, INSPECT, arguments, "STEP_OUTPUT_INVALID")
        unchanged(root, tampered)
    finally:
        extra.unlink()
    inspect(send, arguments, expected)
    unchanged(root, before)


def verify(server, version, root):
    work, scratch = root / "STEP inputs", root / "server temp"
    work.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {(unit, "Pair"): step_assembly(unit) for unit in PINS}
    sources.update({(unit, order): step_assembly(unit, nested=True, reverse_root=order == "DC")
                    for unit in SCALES for order in ("CD", "DC")})
    inputs = {}
    for (unit, order), source in sources.items():
        pin = digest(source)
        if order == "Pair" and (len(source), pin) != PINS[unit]:
            raise ValueError(f"Unexpected {unit} Pair STEP fixture")
        path = work / f"{order}-{unit}.step"
        path.write_bytes(source)
        inputs[unit, order] = path, pin
    before_inputs = inventory(work)

    allocated, cases = set(), {}
    with stdio_session(server, installation, work, scratch) as send:
        schema, = [tool["inputSchema"] for tool in send("tools/list", {})["tools"] if tool["name"] == INSPECT]
        parameters = {"path", "manifestSha256"}
        if (set(schema["required"]) != parameters or set(schema["properties"]) != parameters
                or any(schema["properties"][key]["type"] != "string" for key in parameters)):
            raise ValueError(f"Unexpected STEP geometry input schema: {schema}")

        for (unit, order), (source_path, pin) in inputs.items():
            receipt = import_step(send, source_path, pin)
            path, manifest, models = read_package(receipt, scratch, sources[unit, order], version, order)
            if path.parent in allocated:
                raise ValueError(f"Imports shared a directory: {path.parent}")
            allocated.add(path.parent)
            arguments = dict(path=str(path), manifestSha256=receipt["manifestSha256"])
            expected = expected_geometry(receipt, manifest, models, version, order, SCALES[unit])
            before = inventory(root)
            inspect(send, arguments, expected)
            unchanged(root, before)
            cases[unit, order] = receipt, path, arguments, expected

        receipt, path, arguments, expected = cases["mm", "Pair"]
        copied = copytree(path.parent, root / "copied package") / path.name
        before_copy = inventory(copied.parent)
        confirmed = confirm(send, receipt, snapshot(path.parent), scratch, allocated)
        stale_pin = cases["mm", "DC"][0]["manifestSha256"]
        if stale_pin == arguments["manifestSha256"]:
            raise ValueError("Expected distinct manifest hashes")
        model_path = path.parent / expected["occurrences"][0]["model"]
        rejection_checks(send, root, arguments, expected, stale_pin, model_path, copied, confirmed)

        # Use the exact live path and pin from a separate session as well.
        second_scratch = root / "second session"
        second_scratch.mkdir()
        before = inventory(root)
        with stdio_session(server, installation, work, second_scratch) as second:
            call(second, INSPECT, arguments, "STEP_IMPORT_REQUIRED")
            unchanged(root, before)
        inspect(send, arguments, expected)
        unchanged(root, before)

    if any(folder.exists() for folder in allocated) or any(scratch.iterdir()) or any(second_scratch.iterdir()):
        raise ValueError("Temporary STEP packages or files survived EOF")
    unchanged(copied.parent, before_copy)
    unchanged(work, before_inputs)
    print(version, f"{len(cases)} STEP fixtures, OSD coordinates, rejection recovery and EOF cleanup verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    options = parser.parse_args()
    server = options.server.resolve(strict=True)
    with TemporaryDirectory(prefix="mm-step-geometry-mcp-") as temp:
        for selected in (options.version,) if options.version else VERSIONS:
            verify(server, selected, Path(temp).resolve() / selected)
