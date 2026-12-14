"""Cross-check both pinned Twin exports from the private C# worker via Python and MCP."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_fixed_transfer import snapshot
from verify_layout import stdio_session
from verify_step_csharp import build, inspect_exchange, inspect_layout, read_export, run
from verify_step_fixed_pin import call
from verify_step_nested import check_tree, identify, step_assembly
from verify_step_reorder import Case, mismatch


def verify(send, version, order, cad, *, manifest_pin=None):
    path, data, report = read_export(cad, 4)
    expected_nodes, expected_mesh = {"19": (10, (12, 0)), "20": (14, (24, 28))}[version]
    nodes = data["nodes"]
    if len(nodes) != expected_nodes:
        raise ValueError("Unexpected Twin tree size")
    labels, hashes = {}, {}
    leaves = [node for node in nodes if node["model"] is not None]
    for node, model in zip(leaves, data["models"], strict=True):
        if node["model"] != model["path"] or model["ch"] != "not_requested":
            raise ValueError("Unexpected Twin link")
        raw = (path.parent / model["path"]).read_bytes()
        digest = sha256(raw).hexdigest()
        label, surface, lines = identify(raw)
        if digest != model["sha256"] or (surface, lines) != expected_mesh:
            raise ValueError("Different Twin mesh or hash")
        labels[node["id"]] = label
        hashes[node["id"]] = digest
    if len(set(hashes.values())) != 4 or list(labels.values()) != [a + b for a in order for b in "AB"]:
        raise ValueError(f"Different Twin occurrences in {order}: {labels}")
    rows = check_tree(nodes, labels)
    inspect_exchange(send, path, data)
    args = inspect_layout(send, path, rows, fixed=True, manifest_pin=manifest_pin)
    print(version, order, len(nodes), "nodes", list(labels.values()), expected_mesh, "logs", len(report["logs"]))
    return Case(path, args["layout"]["manifestSha256"], nodes, labels, hashes, rows), args


def compare(send, first, second):
    current, _ = first
    previous, args = second
    if current.nodes != previous.nodes or current.digest == previous.digest or len(mismatch(current.labels, previous.rows)) != 4:
        raise ValueError("Expected identical paths but four swapped occurrences")
    stale = dict(args, path=str(current.manifest))
    for tool in ("preview_machine_layout", "inspect_machine_layout"):
        call(send, tool, stale, "LAYOUT_MANIFEST_MISMATCH")


def main(server):
    sources = {order: step_assembly(nested=True, reverse_root=order == "DC") for order in ("CD", "DC")}
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        worker = build(root / "build")
        run(worker, "19", root / "wrong-pair", sources["CD"], invalid=True)
        run(worker, "19", root / "wrong-twin", step_assembly(), invalid=True, twin=True)
        for order, source in sources.items():
            broken = source[:-1] + bytes([source[-1] ^ 1])
            run(worker, "19", root / ("bad-" + order), broken, invalid=True, twin=True)
        for version in ("19", "20"):
            jobs = {order: run(worker, version, root / (version + order), source, twin=True)
                    for order, source in sources.items()}
            before = [snapshot(cad.parent) for cad in jobs.values()]
            installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
            with stdio_session(server, installation, timeout=60) as send:
                cd, dc = [verify(send, version, order, cad) for order, cad in jobs.items()]
                compare(send, cd, dc)
                compare(send, dc, cd)
            if before != [snapshot(cad.parent) for cad in jobs.values()]:
                raise ValueError("Verification changed files")
            print(version, "C# = Python, MCP X/Z complete, both stale plans rejected, units unknown")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    main(parser.parse_args().server.resolve(strict=True))
