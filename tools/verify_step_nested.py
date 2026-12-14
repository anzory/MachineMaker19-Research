"""Identify four STEP occurrences from geometry, independently of names and tree order."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_layout import EXAMPLE, load, stdio_session
from verify_step_pair import POINTS, export_meshes, primitives, step_assembly, transform


TARGETS = {"CA": "X", "CB": "X", "DA": "Z", "DB": "Z"}


def parent_point(label, p):
    x, y, z = p
    if label == "C":
        return x + 100, y - 50, z + 25
    if label == "D":
        return x - 80, 120 - z, y + 15
    raise ValueError("Unknown placement")


def controls(label, scale=1):
    child = "AB".index(label[1])
    # Apply the unit conversion to the composed point, including both placements.
    return [tuple(scale * coordinate for coordinate in parent_point(label[0], transform(p, child)))
            for p in POINTS]


def identify(data, scale=1):
    surface, lines, _ = primitives(data)
    # This fixture has only integer corners and exactly representable midpoints.
    placements = {label: controls(label, scale) for label in TARGETS}
    labels = [label for label, corners in placements.items() if set(corners).issubset(surface)]
    if len(labels) != 1:
        raise ValueError(f"Expected one placement, got {labels}")
    label, = labels
    corners = placements[label]
    valid = {tuple((x+y)/2 for x, y in zip(a, b)) for a in corners for b in corners}
    if not set(surface + lines).issubset(valid):
        raise ValueError("Unexpected additional vertex")
    return label, len(surface), len(lines)


def check_tree(nodes, labels):
    tree = {n["id"]: n for n in nodes}
    if len(tree) != len(nodes) or tree[""]["parent"] is not None:
        raise ValueError("Expected one root and unique IDs")
    if set(labels) != {key for key, n in tree.items() if n["model"] is not None}:
        raise ValueError("Occurrence mismatch")
    if sorted(labels.values()) != sorted(TARGETS):
        raise ValueError("Missing or repeated placement")
    paths = {}
    visited = set()
    for key, label in labels.items():
        path = []
        while key is not None:
            if key in path or key not in tree:
                raise ValueError("Invalid parent")
            path.append(key)
            key = tree[key]["parent"]
        paths[label] = path[::-1]
        visited.update(path)
    if visited != set(tree) or len({len(p) for p in paths.values()}) != 1:
        raise ValueError("Unexpected branch or inconsistent depth")
    depth = len(paths["CA"])
    if depth not in (5, 6):
        raise ValueError(f"Unexpected path depth {depth}")
    if len({tuple(p[:2]) for p in paths.values()}) != 1 or len({p[2] for p in paths.values()}) != 2:
        raise ValueError("Expected two groups below a common root product")
    for parent in "CD":
        a, b = paths[parent+"A"], paths[parent+"B"]
        if a[:4] != b[:4] or a[4] == b[4]:
            raise ValueError("One group must contain both A and B")
    return [dict(nodeId=n["id"], target=TARGETS[labels[n["id"]]], model=n["model"])
            for n in nodes if n["model"] is not None]


def inspect(server, installation, manifest, rows, others):
    tree = load(EXAMPLE / "nested-job.json")["layout"]["nodes"]
    with stdio_session(server, installation, timeout=60) as send:
        def call(name, bindings):
            layout = dict(nodes=tree, bindings=[dict(nodeId=r["nodeId"], target=r["target"])
                                               for r in reversed(bindings)])
            return send("tools/call", dict(name=name, arguments=dict(path=str(manifest), layout=layout)))

        for other in others:
            if {r["nodeId"] for r in other} == {r["nodeId"] for r in rows}:
                continue
            reply = call("preview_machine_layout", other)
            if not reply.get("isError") or reply["content"][0]["text"].rsplit(": ", 1)[-1] != "LAYOUT_SOURCE":
                raise ValueError("Unexpected result for foreign paths")
            print("Foreign paths rejected with LAYOUT_SOURCE")
        reply = call("inspect_machine_layout", rows)
        text = reply["content"][0]["text"]
        if reply.get("isError"):
            raise ValueError(text[:160])
        report = json.loads(text)
        if (report["units"] != "unknown" or report["millimetresDeclared"] or report["diagnostics"]
                or not report["assemblyComplete"] or not report["geometryChecked"]
                or report["assignments"] != [dict(r, status="ok") for r in rows]):
            raise ValueError("Unexpected layout")
        print("Four occurrences verified via stdio")


def verify(installations, server=None):
    data = step_assembly(nested=True)
    print(f"STEP {len(data)} bytes, SHA {sha256(data).hexdigest()}")
    with TemporaryDirectory() as temp:
        cases = []
        for i, installation in enumerate(installations):
            root = Path(temp).resolve() / str(i)
            root.mkdir()
            nodes, meshes, manifest, _ = export_meshes(installation, root, "mm", nested=True)
            print(f"Export {i+1}: {len(nodes)} nodes, units unknown")
            labels = {}
            if len({m[3] for m in meshes}) != 4:
                raise ValueError("Expected four distinct image digests")
            for key, name, raw, digest in meshes:
                label, surface, lines = identify(raw)
                labels[key] = label
                print(f"{label} {key} {name} {len(raw)} bytes, surface {surface}, lines {lines}, "
                      f"corner {controls(label)[0]}, SHA {digest}")
            rows = check_tree(nodes, labels)
            cases.append((installation, manifest, rows))
        if server:
            for installation, manifest, rows in cases:
                inspect(server, installation, manifest, rows, [r for _, _, r in cases if r is not rows])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installations", type=Path, nargs="+")
    parser.add_argument("--server", type=Path, help="Also check assignments and mismatched paths via MCP")
    args = parser.parse_args()
    verify([p.resolve(strict=True) for p in args.installations], args.server.resolve(strict=True) if args.server else None)
