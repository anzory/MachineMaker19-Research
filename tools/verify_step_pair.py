"""Audit one generated STEP assembly with two occurrences, without CAM or CH."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

from scan_osd import V2_SIZES
from step_pair import POINTS, step_assembly
from verify_milling_worker import IDENTITY, split_pose


def transform(point, index):
    x, y, z = point
    return (x + 10, y + 20, z + 30) if index == 0 else (-y - 12, x + 8, z + 41)


def primitives(data):
    if split_pose(data)[1] != IDENTITY:
        raise ValueError("Expected an explicit identity Matrix")
    surface, lines, boxes = [], [], []
    mode = None
    pos = 105
    while pos < len(data):
        code = data[pos]
        end = pos + 1 + V2_SIZES[code]
        if code == 0:
            mode = struct.unpack_from("<i", data, pos + 1)[0]
        elif code == 1:
            mode = None
        elif code == 3:
            if mode not in (2, 3, 4, 6):
                raise ValueError("Unexpected primitive mode")
            (lines if mode < 4 else surface).append(struct.unpack_from("<3f", data, pos + 1))
        elif code == 6:
            boxes.append((pos, end))
        pos = end
    (start, end), = boxes
    return surface, lines, data[:start] + data[end:]


def geometry(data, index):
    surface, lines, body = primitives(data)
    corners = {transform(p, index) for p in POINTS}
    samples = corners | {tuple((x+y)/2 for x, y in zip(a, b)) for a in corners for b in corners}
    if not corners.issubset(surface) or not set(surface + lines).issubset(samples):
        raise ValueError("Unexpected placement, scale or additional vertex")
    if any(transform(p, index) in surface for p in corners):
        raise ValueError("Double placement could not be distinguished")
    return len(surface), len(lines), len(set(surface)), body


def export_meshes(installation, root, unit, *, nested=False, reverse_root=False):
    source = root / "pair.step"
    generated = step_assembly(unit, nested=nested, reverse_root=reverse_root)
    count = 4 if nested else 2
    with source.open("xb") as f:
        f.write(generated)
    tool = Path(__file__).with_name("audit_assembly.py").resolve()
    result = subprocess.run([sys.executable, "-B", str(tool), str(source), "--export", "--exchange",
                             "--machine-maker", str(installation)], cwd=root, capture_output=True, timeout=90,
                            env=dict(os.environ, TEMP=str(root), TMP=str(root), TMPDIR=str(root)))
    if result.returncode:
        raise ValueError(f"Synthetic STEP export failed ({result.returncode})")
    report = json.loads(result.stdout)
    manifest = Path(report["exchange_path"]).resolve(strict=True)
    if not manifest.is_relative_to(root) or source.read_bytes() != generated:
        raise ValueError("Unexpected export path or changed input")
    doc = json.loads(manifest.read_bytes())
    if (doc["units"] != "unknown" or report["errors"] or doc["diagnostics"]
            or any(n.get("metadata") for n in report["nodes"])):
        raise ValueError("Unexpected units, metadata or export status")
    meshes = [n for n in doc["nodes"] if n["model"] is not None]
    models = {m["path"]: m for m in doc["models"]}
    if (len(meshes) != count or len(doc["models"]) != count or len(models) != count
            or {n["model"] for n in meshes} != set(models)):
        raise ValueError(f"Expected {count} independent OSD references, got {len(meshes)} uses of {len(models)} files")
    results = []
    for node in meshes:
        model = models[node["model"]]
        osd = (manifest.parent / model["path"]).resolve(strict=True)
        if not osd.is_relative_to(manifest.parent):
            raise ValueError("Unexpected model path")
        data = osd.read_bytes()
        if sha256(data).hexdigest() != model["sha256"] or model["ch"] != "not_requested":
            raise ValueError("Unexpected OSD digest or CH")
        results.append((node["id"], node["name"], data, model["sha256"]))
    return doc["nodes"], results, manifest, report


def export(installation, root):
    nodes, meshes, manifest, report = export_meshes(installation, root, "mm")
    results = [(node, name, len(data), *geometry(data, i), digest)
               for i, (node, name, data, digest) in enumerate(meshes)]
    return len(nodes), results, manifest, report


def verify(installation):
    attempts = []
    for _ in range(2):
        with TemporaryDirectory() as temp:
            count, rows, _, _ = export(installation, Path(temp).resolve())
            attempts.append((count, rows))
    (count, first), (again, second) = attempts
    if count != again:
        raise ValueError("Tree size changed")
    print(f"STEP {sha256(step_assembly()).hexdigest()}, {count} nodes, 2 models, units unknown")
    for a, b in zip(first, second, strict=True):
        if a[:-1] != b[:-1]:
            raise ValueError("Node, geometry or bytes outside Box changed between runs")
        node, label, size, surface, lines, unique, body, digest = a
        print(f"{node} {label}: {size} bytes, surface={surface}, lines={lines}, unique surface={unique}, "
              f"equal SHA={digest == b[-1]}, SHA without Box={sha256(body).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    args = parser.parse_args()
    verify(args.installation.resolve(strict=True))
