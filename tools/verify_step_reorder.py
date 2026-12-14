"""Compare old and freshly derived bindings after reversing two synthetic STEP links."""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_layout import EXAMPLE, load, stdio_session
from verify_step_nested import TARGETS, check_tree, controls, export_meshes, identify, step_assembly


@dataclass
class Case:
    manifest: Path
    digest: str
    nodes: list
    labels: dict
    hashes: dict
    rows: list


def read_case(installation, root, reverse):
    root.mkdir()
    nodes, meshes, manifest, _ = export_meshes(installation, root, "mm", nested=True, reverse_root=reverse)
    labels = {key: identify(data)[0] for key, _, data, _ in meshes}
    hashes = {key: digest for key, _, _, digest in meshes}
    digest = sha256(manifest.read_bytes()).hexdigest()
    rows = check_tree(nodes, labels)
    print(f"{root.name} manifest SHA {digest}, {len(nodes)} CAD nodes")
    for row in rows:
        key = row["nodeId"]
        print(key, labels[key], controls(labels[key])[0], row["model"], hashes[key])
    return Case(manifest, digest, nodes, labels, hashes, rows)


def mismatch(labels, assignments):
    actual = {labels[r["nodeId"]]: r["target"] for r in assignments}
    if set(actual) != set(TARGETS) or len(assignments) != len(TARGETS):
        raise ValueError("Incomplete assignments")
    return {key: (actual[key], wanted) for key, wanted in TARGETS.items() if actual[key] != wanted}


def inspect(send, current, previous):
    bindings = [dict(nodeId=r["nodeId"], target=r["target"]) for r in previous.rows]
    layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"], bindings=bindings)
    args = dict(path=str(current.manifest), layout=layout)
    reply = send("tools/call", dict(name="inspect_machine_layout", arguments=args))
    text = reply["content"][0]["text"]
    if reply.get("isError"):
        raise ValueError(text[:160])
    report = json.loads(text)
    targets = {b["nodeId"]: b["target"] for b in bindings}
    expected = [dict(r, target=targets[r["nodeId"]], status="ok") for r in current.rows]
    if (report["units"] != "unknown" or report["millimetresDeclared"] or report["diagnostics"]
            or not report["assemblyComplete"] or not report["geometryChecked"]
            or report["assignments"] != expected):
        raise ValueError("Unexpected inspection")
    return mismatch(current.labels, report["assignments"])


def verify(installation, server=None):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        first = read_case(installation, root / "CD", False)
        control = read_case(installation, root / "repeat", False)
        swapped = read_case(installation, root / "DC", True)
        if first.nodes != control.nodes or first.nodes != swapped.nodes:
            raise ValueError("Tree, captions or model paths changed")
        if first.labels != control.labels or first.rows != control.rows:
            raise ValueError("Unmodified export changed placement")
        for name, other in (("repeat", control), ("DC", swapped)):
            different = sum(first.hashes[key] != digest for key, digest in other.hashes.items())
            print(f"{name}: {different} changed OSD hashes, "
                  f"same manifest bytes: {other.digest == first.digest}")
        wrong = mismatch(swapped.labels, first.rows)
        if wrong and first.digest == swapped.digest:
            raise ValueError("Different placements with unchanged manifest")
        print(f"Previous bindings on DC, actual vs intended: {wrong}")
        if server:
            with stdio_session(server, installation, timeout=60) as send:
                for current, previous, expected in ((first, first, {}), (control, first, {}),
                                                    (swapped, first, wrong), (swapped, swapped, {}),
                                                    (first, swapped, mismatch(first.labels, swapped.rows))):
                    if inspect(send, current, previous) != expected:
                        raise ValueError("Mismatch count or targets changed")
            print("MCP: five inspections verified, including old and current bindings")
        for case in (first, control, swapped):
            if sha256(case.manifest.read_bytes()).hexdigest() != case.digest:
                raise ValueError("Manifest modified during inspection")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    parser.add_argument("--server", type=Path, help="Also test inspect_machine_layout via stdio")
    args = parser.parse_args()
    print("DC STEP SHA", sha256(step_assembly(nested=True, reverse_root=True)).hexdigest())
    verify(args.installation.resolve(strict=True), args.server.resolve(strict=True) if args.server else None)
