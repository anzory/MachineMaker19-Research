"""Measure STEP length scaling and detect same-name OSD substitutions on generated inputs."""
import argparse
from hashlib import sha256
import json
from math import dist, isclose, isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_layout import EXAMPLE, load, stdio_session
from verify_step_pair import POINTS, export_meshes, primitives, step_assembly, transform


SCALES = {"mm": 1, "cm": 10, "m": 1000}


def measure(data, index, scale):
    surface, lines, _ = primitives(data)
    if not surface or not all(isfinite(x) for p in surface + lines for x in p):
        raise ValueError("Missing surface or nonfinite vertex")
    # Recover the right-angle corner from extrema and measure the three directed edges.
    lo = tuple(map(min, zip(*surface)))
    hi = tuple(map(max, zip(*surface)))
    corner = lo if index == 0 else (hi[0], lo[1], lo[2])
    lengths = tuple(hi[i] - lo[i] for i in ((0, 1, 2) if index == 0 else (1, 0, 2)))
    local = (1, 2, 3) if index == 0 else (-2, 1, 3)
    shift = tuple(t - scale*v for t, v in zip(corner, local))
    wanted = (10, 20, 30) if index == 0 else (-12, 8, 41)
    if not all(isclose(v, scale*w, rel_tol=2e-7) for v, w in zip(lengths+shift, (5, 7, 11)+wanted)):
        raise ValueError(f"Unexpected edge lengths {lengths} or translation {shift}")
    corners = [tuple(scale*v for v in transform(p, index)) for p in POINTS]
    valid = [tuple((x+y)/2 for x, y in zip(a, b)) for a in corners for b in corners]
    error = max([min(dist(p, q) for q in surface) for p in corners] +
                [min(dist(p, q) for q in valid) for p in surface + lines])
    if not error <= 1e-5*scale:
        raise ValueError("Corner missing or unexpected vertex")
    return lengths, shift, corner, len(surface), len(lines), error


def inspect(send, manifest, nodes, bad=None):
    rows = [n for n in nodes if n["model"] is not None]
    bindings = [dict(nodeId=n["id"], target=t) for n, t in zip(rows, "XZ", strict=True)]
    layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"], bindings=bindings)
    args = dict(path=str(manifest), layout=layout)
    reply = send("tools/call", dict(name="inspect_machine_layout", arguments=args))
    text = reply["content"][0]["text"]
    if reply.get("isError"):
        raise ValueError(text[:160])
    report = json.loads(text)
    expected = [dict(a, model=n["model"], status="OSD_DIGEST_MISMATCH" if i == bad else "ok")
                for i, (n, a) in enumerate(zip(rows, bindings))]
    if (report["units"] != "unknown" or report["millimetresDeclared"] or report["diagnostics"]
            or report["geometryChecked"] != (bad is None) or report["assemblyComplete"] != (bad is None)
            or report["assignments"] != expected):
        raise ValueError(f"Unexpected response for substitution {bad}: {report['assignments']}")


def verify(installation, server=None):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        records = {}
        for unit, scale in SCALES.items():
            folder = root / unit
            folder.mkdir()
            nodes, meshes, manifest, _ = export_meshes(installation, folder, unit)
            print(f"{unit} STEP {sha256(step_assembly(unit)).hexdigest()}, {len(nodes)} nodes")
            for i, (node, _, data, digest) in enumerate(meshes):
                lengths, shift, point, n, lines, error = measure(data, i, scale)
                print(f"{node} edges {lengths}, shift {shift}, corner {point}, surface {n}, "
                      f"lines {lines}, max error {error:.3g}, SHA {digest}")
            if records and nodes != records["mm"][0]:
                raise ValueError("Tree or OSD paths differ across length units")
            records[unit] = nodes, meshes, manifest

        nodes, original, manifest = records["mm"]
        for group in zip(*(meshes for _, meshes, _ in records.values()), strict=True):
            if len({len(m[2]) for m in group}) != 1 or len({m[3] for m in group}) != len(records):
                raise ValueError("Expected equal OSD sizes and distinct SHA-256 values")
        if server is None:
            return

        paths = [n["model"] for n in nodes if n["model"] is not None]
        with stdio_session(server, installation, timeout=60) as send:
            for _, _, path in records.values():
                inspect(send, path, nodes)
            for unit in ("cm", "m"):
                for bad in range(2):
                    dest = root / f"mixed-{unit}-{bad}"
                    dest.mkdir()
                    copy = dest / manifest.name
                    copy.write_bytes(manifest.read_bytes())
                    for i, name in enumerate(paths):
                        image = (dest / name).resolve()
                        if not image.is_relative_to(dest):
                            raise ValueError("Unexpected image path")
                        image.parent.mkdir(exist_ok=True, parents=True)
                        image.write_bytes((records[unit][1] if i == bad else original)[i][2])
                    inspect(send, copy, nodes, bad)
            inspect(send, manifest, nodes)
        print("MCP: three original exports, four isolated mismatches and recovery verified")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    parser.add_argument("--server", type=Path, help="Also test OSD substitutions through MCP stdio")
    args = parser.parse_args()
    verify(args.installation.resolve(strict=True), args.server.resolve(strict=True) if args.server else None)
