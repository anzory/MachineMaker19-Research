"""Compare geometry from two local audit_assembly.py --export --ch-all reports."""
import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path, PureWindowsPath
import struct

import numpy as np


IDENTITY = tuple(float(i % 5 == 0) for i in range(16))
OSD_FORMATS = ("i", "", "3f", "3f", "3f", "B", "8d", "16d", "6d", "9d", "13d")
CH_FORMATS = ("", "16d", "", "3d", "8d", "3i", "d", "3d", "i", "i")
PLANE_EPSILON_MM = 1e-8


@dataclass
class Report:
    tree: dict
    files: dict
    diagnostics: list


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def local_path(value, directory, suffix, *, relative_only=False):
    if not isinstance(value, str) or not value:
        raise ValueError(f"Missing {suffix} path")
    path = Path(value)
    if path.suffix.lower() != suffix:
        raise ValueError(f"Expected a {suffix} file")
    resolved = (directory / path).resolve()
    if relative_only and (PureWindowsPath(value).anchor or path.anchor or ".." in path.parts
                          or ".." in PureWindowsPath(value).parts
                          or not resolved.is_relative_to(directory.resolve())):
        raise ValueError("OSD reference must stay inside the tree directory")
    return resolved


def tree_nodes(tree):
    pending = [("", None, None, tree)]
    result = {}
    while pending:
        node_id, parent, index, node = pending.pop()
        if not isinstance(node, dict) or set(node) - {"Name", "Items", "Model"}:
            raise ValueError("Only export trees without node transforms are supported")
        name, model, children = node.get("Name"), node.get("Model"), node.get("Items")
        if ((name is not None and not isinstance(name, str))
                or (model is not None and not isinstance(model, str))
                or (children not in (None, "") and not isinstance(children, list))):
            raise ValueError("Invalid tree node")
        result[node_id] = (name, parent, index, model or "")
        for i, child in reversed(list(enumerate(children or []))):
            if child != "":
                pending.append((f"{node_id}/Items/{i}", node_id, i, child))
    return result


def load_report(path):
    report = read_json(path)
    tree_path = local_path(report["tree_path"], path.resolve().parent, ".json")
    tree = tree_nodes(read_json(tree_path))
    audited = {}
    for entry in report["nodes"]:
        node_id = entry["path"]
        if node_id in audited:
            raise ValueError("Duplicate audited node ID")
        model = entry["Model"]
        if model is not None and not isinstance(model, str):
            raise ValueError("Invalid audited model reference")
        model = model or ""
        if model and entry.get("model_status") != "present":
            raise ValueError("Audit contains a model unavailable for comparison")
        audited[node_id] = (entry["Name"], entry["parent"], entry["child_index"], model)
    if audited != tree:
        raise ValueError("Audit nodes disagree with the export tree")

    hulls = {}
    for entry in report["ch"]:
        model = entry["Model"]
        if not isinstance(model, str) or not model or model in hulls or entry["status"] != "ok":
            raise ValueError("Expected one successful CH export per OSD model")
        hulls[model] = local_path(entry["path"], path.resolve().parent, ".ch")
    if set(hulls) != {item[3] for item in tree.values() if item[3]}:
        raise ValueError("CH exports disagree with tree model references")
    files = {node_id: (local_path(item[3], tree_path.parent, ".osd", relative_only=True), hulls[item[3]])
             for node_id, item in tree.items() if item[3]}
    if not files:
        raise ValueError("No model instances to compare")

    diagnostics = []
    for entry in report["errors"]:
        code, line = entry["code"], entry.get("line")
        if code != "converter_error" or type(line) is not int or line < 1:
            raise ValueError("Expected complete geometry audit with only LogSTEP converter diagnostics")
        diagnostics.append({"code": code, "line": line})
    return Report({key: value[:3] for key, value in tree.items()}, files, diagnostics)


def matched_reports(left_path, right_path):
    left, right = load_report(left_path), load_report(right_path)
    if left.tree != right.tree or left.files.keys() != right.files.keys():
        raise ValueError("Assembly node paths, names, parents, indices or model instances differ")
    return left, right


def records(data, formats):
    offset = 105
    layouts = tuple(struct.Struct("<" + fmt) for fmt in formats)
    while offset < len(data):
        code = data[offset]
        if code >= len(layouts):
            raise ValueError("Unknown binary command")
        layout = layouts[code]
        offset += 1
        if offset + layout.size > len(data):
            raise ValueError("Truncated binary command")
        values = layout.unpack_from(data, offset)
        if any(isinstance(v, float) and not math.isfinite(v) for v in values):
            raise ValueError("Non-finite binary geometry")
        yield code, values, offset
        offset += layout.size


def require_identity(matrix):
    if matrix != IDENTITY:
        raise ValueError("Non-identity OSD or CH transform is unsupported")


def primitives(mode, pts, triangles, segments):
    if mode == 4 and len(pts) >= 3 and len(pts) % 3 == 0:
        triangles.update(tuple(sorted(pts[i:i + 3])) for i in range(0, len(pts), 3))
    elif mode == 5 and len(pts) >= 3:
        triangles.update(tuple(sorted(pts[i:i + 3])) for i in range(len(pts) - 2))
    elif mode == 6 and len(pts) >= 3:
        triangles.update(tuple(sorted((pts[0], pts[i], pts[i + 1]))) for i in range(1, len(pts) - 1))
    elif mode == 1 and len(pts) >= 2 and len(pts) % 2 == 0:
        segments.update(tuple(sorted(pair)) for pair in zip(pts[::2], pts[1::2]))
    elif mode in (2, 3) and len(pts) >= 2:
        segments.update(tuple(sorted(pair)) for pair in zip(pts, pts[1:]))
        if mode == 2:
            segments[tuple(sorted((pts[-1], pts[0])))] += 1
    else:
        raise ValueError("Invalid OSD primitive or vertex count")


def read_osd(data):
    if (len(data) <= 105 or b"OpenGL stream file (version 2.00)" not in data[:100]
            or struct.unpack_from("<i", data, 101)[0] != 2):
        raise ValueError("Expected OSD 2.00 stream")
    triangles, segments = Counter(), Counter()
    snap_counts = dict(points=0, lines=0, arcs=0)
    snap_types = {8: "points", 9: "lines", 10: "arcs"}
    sequence = hashlib.sha256()
    mode = None
    for code, values, offset in records(data, OSD_FORMATS):
        if code == 0:
            if mode is not None or not 1 <= values[0] <= 6:
                raise ValueError("Invalid OSD Begin command")
            mode, points = values[0], []
        elif code == 1:
            if mode is None:
                raise ValueError("OSD End outside primitive")
            primitives(mode, points, triangles, segments)
            mode = None
        elif code == 3:
            if mode is None:
                raise ValueError("OSD vertex outside primitive")
            points.append(values)
            if mode >= 4:
                sequence.update(data[offset:offset + 12])
        elif code == 7:
            require_identity(values)
        elif code in snap_types:
            snap_counts[snap_types[code]] += 1
    if mode is not None or not (triangles or segments):
        raise ValueError("Unfinished or empty OSD geometry")
    return triangles, segments, sequence.digest(), snap_counts


def read_ch(data):
    if (len(data) <= 105 or b"CH stream file (version 1.00)" not in data[1:1 + min(data[0], 104)]
            or struct.unpack_from("<i", data, 101)[0] != 1):
        raise ValueError("Expected CH 1.00 stream")
    hulls = []
    points = None
    preset = None
    for code, values, _ in records(data, CH_FORMATS):
        if code == 0:
            if points is not None:
                raise ValueError("Nested CH hulls")
            points, faces = [], []
        elif code == 1:
            require_identity(values)
        elif code == 2:
            if not points or not faces or any(i < 0 or i >= len(points) for face in faces for i in face):
                raise ValueError("Invalid CH hull or face index")
            hulls.append((points, faces))
            points = None
        elif code in (3, 5):
            if points is None:
                raise ValueError("CH geometry outside hull")
            (points if code == 3 else faces).append(values)
        elif code == 9:
            if values[0] != 1:
                raise ValueError("Only pmLow CH exports are supported")
            preset = values[0]
    if points is not None or not hulls:
        raise ValueError("Unfinished or empty CH geometry")
    if preset is None:
        raise ValueError("Missing CH preset")
    return hulls


def canonical_hulls(hulls):
    return Counter(tuple(sorted(tuple(sorted(points[i] for i in face)) for face in faces))
                   for points, faces in hulls)


def solid(hull):
    points, indices = hull
    used = {i for face in indices for i in face}
    edges = Counter(tuple(sorted((face[i], face[i - 1]))) for face in indices for i in range(3))
    if len(used) != len(points) or set(edges.values()) != {2}:
        raise ValueError("CH hull is not a closed triangular mesh")
    vertices = np.asarray(points)
    faces = vertices[np.asarray(indices)]
    normals = np.cross(faces[:, 1] - faces[:, 0], faces[:, 2] - faces[:, 0])
    lengths = np.linalg.norm(normals, axis=1)
    if np.any(lengths <= 1e-14):
        raise ValueError("Nonidentical CH contains a degenerate face")
    normals /= lengths[:, None]
    directions = ((faces[:, 0] - vertices.mean(axis=0)) * normals).sum(axis=1)
    if np.any(directions == 0.0):
        raise ValueError("CH hull has no interior at its vertex centroid")
    normals *= np.sign(directions[:, None])
    offsets = (normals * faces[:, 0]).sum(axis=1)
    if np.max(vertices @ normals.T - offsets) > PLANE_EPSILON_MM:
        raise ValueError("CH hull is not convex")
    return vertices, faces, normals, offsets


def nearest_point(point, faces):
    a, b, c = faces.transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    normals /= np.linalg.norm(normals, axis=1)[:, None]
    projected = point - ((point - a) * normals).sum(axis=1)[:, None] * normals
    inside = np.ones(len(faces), dtype=bool)
    edge_points = []
    for start, end in ((a, b), (b, c), (c, a)):
        edge = end - start
        t = ((point - start) * edge).sum(axis=1) / (edge * edge).sum(axis=1)
        edge_points.append(start + t.clip(0, 1)[:, None] * edge)
        inside &= (np.cross(edge, projected - start) * normals).sum(axis=1) >= 0
    candidates = np.concatenate([projected[inside], *edge_points])
    distances = np.linalg.norm(candidates - point, axis=1)
    best = distances.argmin()
    return float(distances[best]), candidates[best]


def zero_distance():
    return dict(max_mm=0.0, point_mm=None, nearest_mm=None, vector_mm=None)


def directed_distance(source, target):
    points = np.unique(np.vstack([v for v, _, _, _ in source]), axis=0)
    outside = np.ones(len(points), dtype=bool)
    for _, _, normals, offsets in target:
        outside &= np.max(points @ normals.T - offsets, axis=1) > PLANE_EPSILON_MM

    result = zero_distance()
    if not outside.any():
        return result

    faces = np.vstack([f for _, f, _, _ in target])
    lower, upper = faces.min(axis=1), faces.max(axis=1)
    for point in points[outside]:
        # A face vertex gives an upper bound. Its bounding box gives a lower bound.
        bound = np.linalg.norm(faces[:, 0] - point, axis=1).min()
        box_distance = np.linalg.norm(np.maximum(0, np.maximum(lower - point, point - upper)), axis=1)
        distance, nearest = nearest_point(point, faces[box_distance <= bound + PLANE_EPSILON_MM])
        if distance > result["max_mm"]:
            result = dict(max_mm=distance, point_mm=point.tolist(), nearest_mm=nearest.tolist(),
                          vector_mm=(nearest - point).tolist())
    return result


def compare_osd(left, right):
    a, b = read_osd(left), read_osd(right)
    return dict(triangles_equal=a[0] == b[0], lines_equal=a[1] == b[1],
                surface_sequence_equal=a[2] == b[2],
                triangle_counts=[a[0].total(), b[0].total()],
                line_segment_counts=[a[1].total(), b[1].total()],
                snap_counts=[a[3], b[3]])


def compare_ch(left, right, tolerance):
    identical = left == right
    a = read_ch(left)
    b = a if identical else read_ch(right)
    matched = len(a) if identical else (canonical_hulls(a) & canonical_hulls(b)).total()
    if matched == len(a) == len(b):
        # Equal face multisets suffice even if a repeated face is degenerate.
        forward, reverse = zero_distance(), zero_distance()
    else:
        left_solids, right_solids = [solid(hull) for hull in a], [solid(hull) for hull in b]
        forward = directed_distance(left_solids, right_solids)
        reverse = directed_distance(right_solids, left_solids)
    maximum = max(forward["max_mm"], reverse["max_mm"])
    return dict(bytes_equal=identical, hull_counts=[len(a), len(b)], matched_hulls=matched,
                triangle_counts=[sum(len(f) for _, f in hulls) for hulls in (a, b)],
                left_to_right=forward, right_to_left=reverse, max_mm=maximum,
                sampled_within_tolerance=maximum <= tolerance)


def compare(left, right, tolerance):
    if not math.isfinite(tolerance) or tolerance <= PLANE_EPSILON_MM:
        raise ValueError(f"Tolerance must be finite and above {PLANE_EPSILON_MM:g} mm")
    rows = []
    for node_id, (left_osd, left_ch) in left.files.items():
        right_osd, right_ch = right.files[node_id]
        try:
            osd = compare_osd(left_osd.read_bytes(), right_osd.read_bytes())
            ch = compare_ch(left_ch.read_bytes(), right_ch.read_bytes(), tolerance)
        except ValueError as exc:
            raise ValueError(f"Node {node_id!r}: {exc}") from exc
        rows.append(dict(node_id=node_id, osd=osd, ch=ch))

    summary = dict(
        tree_nodes=len(left.tree),
        model_instances=len(rows),
        osd_geometry_identical=sum(row["osd"]["triangles_equal"] and row["osd"]["lines_equal"] for row in rows),
        osd_surface_sequence_changed=sum(not row["osd"]["surface_sequence_equal"] for row in rows),
        ch_bytes_identical=sum(row["ch"]["bytes_equal"] for row in rows),
        ch_hulls_identical=sum(all(n == row["ch"]["matched_hulls"] for n in row["ch"]["hull_counts"]) for row in rows),
        ch_sampled_within_tolerance=sum(row["ch"]["sampled_within_tolerance"] for row in rows),
    )
    return dict(units="mm", preset="pmLow", tolerance_mm=tolerance, containment_epsilon_mm=PLANE_EPSILON_MM,
                metric="Both directed maxima over source hull vertices to the other union of closed "
                       "convex solids. This samples a lower bound on Hausdorff distance.",
                summary=summary, logstep_diagnostics=dict(left=left.diagnostics, right=right.diagnostics),
                rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("--tolerance-mm", type=float, required=True,
                        help="assumes both exports are in mm in the same assembly coordinate system")
    args = parser.parse_args()
    try:
        left, right = matched_reports(args.left, args.right)
        result = compare(left, right, args.tolerance_mm)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    main()
