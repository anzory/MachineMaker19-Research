"""Verify MM-09 layout previews, rejection codes and recovery over one MCP session."""
import argparse
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
from itertools import permutations
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from verify_exchange import stdio_session


EXAMPLE = Path(__file__).resolve().parents[1] / "contracts/layout"
TOOL = "preview_machine_layout"


def compare(expected, actual, path="$"):
    """Report the first differing field without dumping the entire assembly."""
    if type(expected) is not type(actual):
        raise ValueError(f"{path}: expected {type(expected).__name__}, got {type(actual).__name__}")
    if isinstance(expected, dict):
        if expected.keys() != actual.keys():
            raise ValueError(f"{path}: differing keys {sorted(expected.keys() ^ actual.keys())}")
        for key in expected:
            compare(expected[key], actual[key], f"{path}.{key}")
    elif isinstance(expected, list):
        if len(expected) != len(actual):
            raise ValueError(f"{path}: expected {len(expected)} items, got {len(actual)}")
        for i, (left, right) in enumerate(zip(expected, actual)):
            compare(left, right, f"{path}[{i}]")
    elif expected != actual:
        raise ValueError(f"{path}: expected {expected!r}, got {actual!r}")


def invalid_layouts(layout):
    for code, mutate in (
        ("LAYOUT_TREE", lambda p: p["nodes"][2].update(parent="X")),
        ("LAYOUT_SOURCE", lambda p: p["bindings"][0].update(nodeId="/Items/0")),
        ("LAYOUT_TARGET", lambda p: p["bindings"][0].update(target="z")),
        ("LAYOUT_DUPLICATE", lambda p: p["bindings"].append(dict(nodeId="/Items/1", target="X"))),
        ("LAYOUT_INCOMPLETE", lambda p: p["bindings"].pop(0)),
        ("LAYOUT_FORMAT", lambda p: p.update(typo=True)),
    ):
        plan = deepcopy(layout)
        mutate(plan)
        yield code, plan


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def check_geometry(send, installation, layout):
    """Keep installed files read-only, including during the digest mismatch test."""
    data = (installation.parent / "Machines/Schemas/Abstract/Images/LowerEDMHead.osd").read_bytes()
    doc = load(EXAMPLE / "example.mm.json")
    doc["diagnostics"] = []
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "images").mkdir()
        for model in doc["models"]:
            (root / model["path"]).write_bytes(data)
            model["sha256"] = sha256(data).hexdigest()
        manifest = root / "case.mm.json"

        def call(name):
            args = {"path": str(manifest)}
            if name != "inspect_assembly":
                args["layout"] = layout
            result = send("tools/call", dict(name=name, arguments=args))
            if result.get("isError"):
                raise ValueError(f"{name} rejected a valid manifest")
            return json.loads(result["content"][0]["text"])

        def check(statuses, complete):
            manifest.write_text(json.dumps(doc), encoding="utf-8")
            inspection = call("inspect_assembly")
            preview = call(TOOL)
            report = call("inspect_machine_layout")
            compare(complete, inspection["complete"])
            compare([statuses[0], statuses[2]], [m["status"] for m in inspection["models"]])
            assignments = [dict(a, status=s) for a, s in zip(preview["assignments"], statuses, strict=True)]
            compare(dict(schema="mm.layout-inspection/1", units=doc["units"], nodes=layout["nodes"],
                         assignments=assignments, models=inspection["models"], diagnostics=doc["diagnostics"],
                         assemblyComplete=complete, geometryChecked=all(s == "ok" for s in statuses),
                         millimetresDeclared=doc["units"] == "mm", chChecked=False, kinematicsChecked=False),
                    report)

        ok = ["ok"] * 3
        check(ok, True)
        doc["units"] = "unknown"
        check(ok, True)
        doc["units"] = "mm"
        doc["diagnostics"] = [{"code": "converter_error", "line": 6}]
        check(ok, False)
        doc["diagnostics"] = []
        doc["models"][1]["ch"] = "error"
        check(ok, False)
        doc["models"][1]["ch"] = "not_requested"
        (root / "images/slide.osd").write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        check(["OSD_DIGEST_MISMATCH", "OSD_DIGEST_MISMATCH", "ok"], False)
        (root / "images/slide.osd").write_bytes(data)
        check(ok, True)
    print("MM-09 geometry passed: six states, two model paths and three occurrences")


def check_placements(send, manifest, layout):
    poses = load(EXAMPLE / "poses.json")
    expected = load(EXAMPLE / "placed.json")

    def check(data, code=None, path=manifest, plan=layout, answer=expected):
        args = dict(path=str(path), layout=plan, poses=data)
        result = send("tools/call", dict(name="preview_machine_placements", arguments=args))
        text = result["content"][0]["text"]
        if code is not None:
            if not result.get("isError") or text.rsplit(": ", 1)[-1] != code:
                raise ValueError(f"Expected {code}, got {text[:160]}")
        elif result.get("isError"):
            raise ValueError(text[:160])
        else:
            compare(answer, json.loads(text))

    check(poses)
    for code, mutate in (
        ("POSE_FORMAT", lambda p: p.update(extra=True)),
        ("POSE_UNITS", lambda p: p.update(units="unknown")),
        ("POSE_SOURCE", lambda p: p["placements"][0].update(nodeId="/Items/0")),
        ("POSE_INCOMPLETE", lambda p: p["placements"].pop()),
        ("POSE_DUPLICATE", lambda p: p["placements"].append(p["placements"][0])),
    ):
        data = deepcopy(poses)
        mutate(data)
        check(data, code)
    for index, value in ((2, -1), (2, 1.01), (0, 0.1), (12, 1), (15, 0), (0, 1e300)):
        data = deepcopy(poses)
        data["placements"][0]["matrixRowMajor"][index] = value
        check(data, "POSE_MATRIX")
    data = deepcopy(poses)
    data["placements"][0]["matrixRowMajor"].pop()
    check(data, "POSE_MATRIX")
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "unknown.mm.json"
        doc = load(manifest)
        doc["units"] = "unknown"
        path.write_text(json.dumps(doc), encoding="utf-8")
        check(poses, "POSE_UNITS", path)
    # Research #1 comment 7691755735. Keep Z translation, vary only R or the last row.
    accepted = deepcopy(poses)
    z = accepted["placements"][0]["matrixRowMajor"]
    z[:3], z[4:7], z[8:11] = [1, 1e-9, 0], [0, 1, 0], [0, 0, 1]
    answer = deepcopy(expected)
    answer["assignments"][2]["matrixRowMajor"] = z
    check(accepted, answer=answer)
    for shear, scale, last in ((1.0001e-9, 1, 0), (0, 1.0000000004, 0), (0, 1, 1e-12)):
        rejected = deepcopy(accepted)
        m = rejected["placements"][0]["matrixRowMajor"]
        m[0] = m[5] = m[10] = scale
        m[1], m[12] = shear, last
        check(rejected, "POSE_MATRIX")
    check(accepted, answer=answer)
    check(poses)
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "base.mm.json"
        doc, plan, data, answer = load(manifest), deepcopy(layout), deepcopy(poses), deepcopy(expected)
        doc["nodes"][0]["model"] = "images/head.osd"
        path.write_text(json.dumps(doc), encoding="utf-8")
        base = dict(nodeId="", target="Base")
        matrix = [1, 0, 0, -10, 0, 0, -1, 50, 0, 1, 0, 60, 0, 0, 0, 1]
        plan["bindings"].append(base)
        data["placements"].append(dict(nodeId="", matrixRowMajor=matrix))
        answer["assignments"].insert(0, dict(**base, model="images/head.osd", matrixRowMajor=matrix))
        check(data, path=path, plan=plan, answer=answer)
    check_repeated_pose(send, layout)
    print("MM-09 placements passed: 16 rejections, tolerance boundary, root order, recovery and two local points")


def check_repeated_pose(send, layout):
    """Cross-check Research #1 comment 7691050164 using one bracket in two frames."""
    doc = load(EXAMPLE.parent / "example.mm.json")
    doc["units"] = "mm"
    right = dict(nodeId="/Items/1", target="Y")
    left = dict(nodeId="/Items/0", target="X")
    plan = dict(nodes=layout["nodes"], bindings=[right, left])
    x = [0.6, -0.8, 0, 1.25, 0.8, 0.6, 0, 2, 0, 0, 1, 3, 0, 0, 0, 1]
    y = [1, 0, 0, -2.5, 0, 0, -1, 4, 0, 1, 0, 6, 0, 0, 0, 1]
    poses = dict(units="mm", placements=[
        dict(nodeId=right["nodeId"], matrixRowMajor=y),
        dict(nodeId=left["nodeId"], matrixRowMajor=x)])
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "brackets.mm.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        args = dict(path=str(path), layout=plan, poses=poses)
        result = send("tools/call", dict(name="preview_machine_placements", arguments=args))
        if result.get("isError"):
            raise ValueError(result["content"][0]["text"][:150])
        report = json.loads(result["content"][0]["text"])
        if list(path.parent.iterdir()) != [path]:
            raise ValueError("Unexpected output beside the input manifest")
    rows = [dict(**left, model="images/bracket.osd", matrixRowMajor=x),
            dict(**right, model="images/bracket.osd", matrixRowMajor=y)]
    compare(dict(schema="mm.placement-preview/1", units="mm", nodes=plan["nodes"],
                 assignments=rows, diagnostics=doc["diagnostics"], geometryChecked=False,
                 kinematicsChecked=False), report)
    for row, expected in zip(report["assignments"], [(0.25, 4, 6, 1), (-1.5, 1, 8, 1)], strict=True):
        m = [Decimal(str(value)) for value in row["matrixRowMajor"]]
        point = tuple(sum(a * b for a, b in zip(m[i:i + 4], (1, 2, 3, 1), strict=True))
                      for i in range(0, 16, 4))
        if point != expected:
            raise ValueError(f"Unexpected transformed point for {row['target']}: {point}")


def check_export(send, installation, layout):
    base = installation.parent / "Machines/Schemas"
    mesh_bytes = (base / "Abstract/Images/LowerEDMHead.osd").read_bytes()
    empty = (base / "Milling/5-axis (AB)/Mira2/Images/AxisY.osd").read_bytes()
    poses = load(EXAMPLE / "poses.json")
    placed = load(EXAMPLE / "placed.json")
    doc = load(EXAMPLE / "example.mm.json")
    doc["diagnostics"] = []
    digest = sha256(mesh_bytes).hexdigest()
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        manifest = root / "export.mm.json"
        (root / "images").mkdir()
        for model in doc["models"]:
            (root / model["path"]).write_bytes(mesh_bytes)
            model["sha256"] = digest

        def check(blockers, plan=layout, slide="ok", head="ok"):
            manifest.write_text(json.dumps(doc), encoding="utf-8")
            before = {f.relative_to(root): f.read_bytes() for f in root.rglob("*") if f.is_file()}
            args = dict(path=str(manifest), layout=plan, poses=poses)
            result = send("tools/call", dict(name="check_milling_export", arguments=args))
            if result.get("isError"):
                raise ValueError(result["content"][0]["text"][:150])
            report = json.loads(result["content"][0]["text"])
            targets = {b["nodeId"]: b["target"] for b in plan["bindings"]}
            models = {m["path"]: m for m in doc["models"]}
            rows = deepcopy(placed["assignments"])
            if doc["nodes"][0]["model"]:
                rows.insert(0, dict(nodeId="", model="images/slide.osd", matrixRowMajor=base_pose))
            for row in rows:
                status = slide if row["model"] == "images/slide.osd" else head
                target = targets[row["nodeId"]]
                asset = models[row["model"]]
                row.update(target=target, status=status, image=f"Images/{target}.osd",
                           sha256=asset["sha256"], ch=asset["ch"])
            compare(dict(schema="mm.milling-export-check/1", template="MillMachine_3d_Z_Tool_YX_Workpiece",
                         inputsAccepted=not blockers, blockers=blockers, units="mm", nodes=plan["nodes"],
                         assignments=rows, diagnostics=doc["diagnostics"], chChecked=False,
                         kinematicsChecked=False), report)
            if before != {f.relative_to(root): f.read_bytes() for f in root.rglob("*") if f.is_file()}:
                raise ValueError("Read-only export check modified the fixture")

        check([])
        plan = deepcopy(layout)
        plan["nodes"][1]["parent"] = "Base"
        check(["TEMPLATE_TREE"], plan)
        doc["diagnostics"] = [{"code": "converter_error", "line": 6}]
        check(["SOURCE_DIAGNOSTICS"])
        doc["diagnostics"] = []
        doc["models"][0]["ch"] = "error"
        check(["CH_ERROR"])
        doc["models"][0]["ch"] = "not_requested"
        (root / "images/slide.osd").unlink()
        check(["MODEL_UNAVAILABLE"], slide="FILE_NOT_FOUND")
        (root / "images/slide.osd").write_bytes(mesh_bytes)
        plan = deepcopy(layout)
        plan["bindings"][1]["target"] = "X"
        check(["TARGET_REUSED"], plan)
        doc["models"][0]["sha256"] = None
        check(["MODEL_UNAVAILABLE"], slide="MISSING_AT_EXPORT")
        doc["models"][0]["sha256"] = digest
        (root / "images/slide.osd").write_bytes(mesh_bytes[:-1] + bytes([mesh_bytes[-1] ^ 1]))
        check(["MODEL_UNAVAILABLE"], slide="OSD_DIGEST_MISMATCH")
        (root / "images/head.osd").write_bytes(empty)
        doc["models"][1]["sha256"] = sha256(empty).hexdigest()
        doc["models"][0]["ch"] = "error"
        doc["diagnostics"] = [{"code": "converter_error", "line": 6}]
        plan["nodes"][1]["parent"] = "Base"
        check(["TEMPLATE_TREE", "TARGET_REUSED", "SOURCE_DIAGNOSTICS", "CH_ERROR",
               "MODEL_UNAVAILABLE", "EMPTY_MESH"], plan, "OSD_DIGEST_MISMATCH", "OSD_NO_PRIMITIVES")
        doc["diagnostics"] = []
        doc["models"][0]["ch"] = "not_requested"
        (root / "images/slide.osd").write_bytes(mesh_bytes)
        check(["EMPTY_MESH"], head="OSD_NO_PRIMITIVES")
        (root / "images/head.osd").write_bytes(mesh_bytes)
        doc["models"][1]["sha256"] = digest
        check([])

        # Additional reports from Research #1 comment 7691890298.
        lines = mesh_bytes[:105] + b"".join(struct.pack("<BiB", 0, mode, 1) for mode in (1, 2, 3))
        (root / "images/head.osd").write_bytes(lines)
        doc["models"][1]["sha256"] = sha256(lines).hexdigest()
        check(["EMPTY_MESH"])
        matrix = struct.pack("<B16d", 7, *(int(i % 5 == 0) for i in range(16)))
        duplicate = mesh_bytes + matrix * 2
        (root / "images/head.osd").write_bytes(duplicate)
        doc["models"][1]["sha256"] = sha256(duplicate).hexdigest()
        check(["MODEL_UNAVAILABLE"], head="OSD_MULTIPLE_MATRICES")
        (root / "images/head.osd").write_bytes(mesh_bytes)
        doc["models"][1]["sha256"] = digest
        doc["models"].reverse()
        doc["nodes"][0]["model"] = "images/slide.osd"
        plan = deepcopy(layout)
        plan["bindings"].append(dict(nodeId="", target="Base"))
        base_pose = [1, 0, 0, -10, 0, 0, -1, 50, 0, 1, 0, 60, 0, 0, 0, 1]
        poses["placements"].append(dict(nodeId="", matrixRowMajor=base_pose))
        check([], plan)
        plan["bindings"][-1]["target"] = "X"
        check(["TARGET_REUSED"], plan)
    print("MM-09 export inputs passed: 15 states, six blockers, read-only recovery")


def check_binding_orders(check, layout):
    """Reproduce the two independent cases from Research #1, comment 7690877777."""
    first = EXAMPLE.parent / "example.mm.json"
    original = load(first)
    left = dict(nodeId="/Items/0", target="X")
    right = dict(nodeId="/Items/1", target="Y")
    expected = dict(schema="mm.layout-preview/1", units="unknown", nodes=layout["nodes"],
                    assignments=[dict(**b, model="images/bracket.osd") for b in (left, right)],
                    diagnostics=original["diagnostics"], geometryChecked=False)
    check(first, dict(nodes=layout["nodes"], bindings=[right, left]), answer=expected)

    doc = load(EXAMPLE / "example.mm.json")
    for node in doc["nodes"][:2]:
        node["model"] = "images/slide.osd"
    nodes = [layout["nodes"][i] for i in (1, 3, 0, 2)]
    targets = ("Base", "Z", "X", "Y", "Z")
    rows = [dict(nodeId=n["id"], target=t, model=n["model"])
            for n, t in zip(doc["nodes"], targets, strict=True)]
    bindings = [dict(nodeId=r["nodeId"], target=r["target"]) for r in rows]
    expected = dict(schema="mm.layout-preview/1", units="mm", nodes=nodes,
                    assignments=rows, diagnostics=doc["diagnostics"], geometryChecked=False)
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "five.mm.json"
        path.write_text(json.dumps(doc), encoding="utf-8")
        for order in permutations(bindings):
            check(path, dict(nodes=nodes, bindings=order), answer=expected)
        for target in ("Base", "X"):
            twice = bindings + [dict(nodeId="", target=target)]
            check(path, dict(nodes=nodes, bindings=twice), code="LAYOUT_DUPLICATE")
        check(path, dict(nodes=nodes, bindings=bindings[1:]), code="LAYOUT_INCOMPLETE")
    print("MM-09: 132 comparisons passed including the eight shared checks")


def verify(server, cases=(), rejections=(), installation=None, placements=False, export_check=False,
           binding_orders=False):
    manifest = EXAMPLE / "example.mm.json"
    layout = load(EXAMPLE / "layout.json")
    expected = load(EXAMPLE / "expected.json")
    with stdio_session(server, installation, timeout=60) as send:
        def check(source, plan, *, answer=None, code=None):
            args = dict(path=str(Path(source).resolve(strict=True)), layout=plan)
            result = send("tools/call", dict(name=TOOL, arguments=args))
            block, = result["content"]
            text = block["text"]
            if code is not None:
                if result.get("isError") is not True or text.rsplit(": ", 1)[-1] != code:
                    raise ValueError(f"Expected {code}, got {text[:160]}")
            else:
                if result.get("isError"):
                    raise ValueError(f"Unexpected rejection: {text[:160]}")
                compare(answer, json.loads(text))

        check(manifest, layout, answer=expected)
        for code, plan in invalid_layouts(layout):
            check(manifest, plan, code=code)
        check(manifest, layout, answer=expected)
        if binding_orders:
            check_binding_orders(check, layout)
        for source, plan, answer in cases:
            check(source, load(plan), answer=load(answer))
        for source, plan, code in rejections:
            check(source, load(plan), code=code)
        if rejections:
            check(manifest, layout, answer=expected)
        if placements:
            check_placements(send, manifest, layout)
        if installation:
            check_geometry(send, installation, layout)
        if export_check:
            if not installation:
                raise ValueError("--export-check requires --installation")
            check_export(send, installation, layout)
    print(f"MM-09 passed: shared example, six errors, recovery, "
          f"{len(cases)} extra previews and {len(rejections)} extra rejections")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--placements", action="store_true", help="Check local poses and rejection codes")
    parser.add_argument("--binding-orders", action="store_true", help="Compare repeated references and all 120 binding orders")
    parser.add_argument("--export-check", action="store_true", help="Check milling export inputs without writing a machine")
    parser.add_argument("--installation", type=Path, help="MachineMaker directory for local OSD checks")
    parser.add_argument("--case", nargs=3, action="append", default=[],
                        metavar=("MANIFEST", "LAYOUT", "EXPECTED"))
    parser.add_argument("--reject", nargs=3, action="append", default=[],
                        metavar=("MANIFEST", "LAYOUT", "ERROR_CODE"))
    args = parser.parse_args()
    verify(args.server.resolve(strict=True), args.case, args.reject,
           args.installation.resolve(strict=True) if args.installation else None, args.placements,
           args.export_check, args.binding_orders)
