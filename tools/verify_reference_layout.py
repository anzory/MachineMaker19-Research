"""Cross-check a proposed assembly-zero localization against independent nested controls."""
import argparse
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_fixed_plan import plan_images
from verify_layout import EXAMPLE, load, stdio_session
from verify_nested_layout import EMPTY, POINTS, prepare
from verify_reference_points import ZERO, add, joint_offsets, sub


def rigid(m):
    if (not isinstance(m, list) or len(m) != 16 or m[12:] != [0, 0, 0, 1]
            or any(type(x) not in (int, float) or not isfinite(x) for x in m)):
        return False
    for i in range(3):
        for j in range(i, 3):
            dot = sum(m[r+i] * m[r+j] for r in (0, 4, 8))
            if not abs(dot - int(i == j)) <= 1e-9:
                return False
    det = (m[0]*(m[5]*m[10]-m[6]*m[9]) - m[1]*(m[4]*m[10]-m[6]*m[8])
           + m[2]*(m[4]*m[9]-m[5]*m[8]))
    return abs(det - 1) <= 1e-9


def matrices(value, ids, assembly):
    keys = {"frame", "units", "placements"} if assembly else {"units", "placements"}
    if (not isinstance(value, dict) or set(value) != keys or value["units"] != "mm"
            or (assembly and value["frame"] != "assembly-zero") or not isinstance(value["placements"], list)):
        raise ValueError("POSE_FORMAT")
    result = {}
    for item in value["placements"]:
        if (not isinstance(item, dict) or set(item) != {"nodeId", "matrixRowMajor"}
                or not isinstance(item["nodeId"], str) or item["nodeId"] not in ids
                or item["nodeId"] in result or not rigid(item["matrixRowMajor"])):
            raise ValueError("POSE_FORMAT")
        result[item["nodeId"]] = item["matrixRowMajor"]
    if result.keys() != ids:
        raise ValueError("POSE_INCOMPLETE")
    return result


ABSENT = object()


def localize(routes, ref, assembly, *, explicit=ABSENT):
    """Routes are the validated, manifest-ordered output of plan_images."""
    joint_offsets(ref, "axes")
    ids = {row["nodeId"] for row in routes}
    source = matrices(assembly, ids, True)
    given = matrices(explicit, ids, False) if explicit is not ABSENT else None
    local = []
    for row in routes:
        key = row["nodeId"]
        origin = ref["tableCenter"] if row["target"] in ("Y", "X") else ref["spindleFace"]
        m = source[key].copy()
        m[3:12:4] = sub(m[3:12:4], origin)
        if not rigid(m):
            raise ValueError("REFERENCE_FORMAT")
        if given is not None and m != given[key]:
            raise ValueError("REFERENCE_CONFLICT")
        local.append(dict(nodeId=key, matrixRowMajor=m))
    return dict(units="mm", placements=local)


def transform(m, p):
    return tuple(sum(m[i+k]*x for k, x in enumerate((*p, 1))) for i in (0, 4, 8))


def verify_case(preview, job, sample, example):
    ref = sample["referencePoints"]
    empty = [a["nodeId"] for a in preview["assignments"] if a["model"] == EMPTY]
    routes = plan_images(preview, job["fixedNodeIds"], job["allowEmptyAxes"], empty)
    expected = [{k: row[k] for k in ("nodeId", "target", "fixedId", "image")} for row in job["expected"]]
    if routes != expected or empty != ["/Items/2"]:
        raise ValueError("Unexpected routes")
    assembly = example["assemblyPoses"]
    local = localize(routes, ref, assembly)
    translations = example["expectedLocalTranslations"][sample["comment"]]
    src = {p["nodeId"]: p["matrixRowMajor"] for p in assembly["placements"]}
    base = dict(frame="Base", units="mm", placements=[])
    for a, p in zip(preview["assignments"], local["placements"], strict=True):
        key = a["nodeId"]
        m = src[key].copy()
        m[3:12:4] = translations[key]
        if p != dict(nodeId=key, matrixRowMajor=m):
            raise ValueError(f"Local pose changed for {key}")
        parent = tuple(sample["workpieceBase"]) if a["target"] in ("X", "Y") else ZERO
        for vertex in POINTS.get(a["model"], ()):
            if add(transform(m, vertex), parent) != sub(transform(src[key], vertex), ref["spindleFace"]):
                raise ValueError(f"Point mismatch for {key}")
        if key in ("/Items/0/Items/0", "/Items/0/Items/1"):
            point = (1, 2, 3) if a["target"] == "X" else (2, 3, 5)
            if list(add(transform(m, point), parent)) != sample["firstBase"][a["target"]]:
                raise ValueError("Independent control point mismatch")
        m[3:12:4] = add(m[3:12:4], parent)
        base["placements"].append(dict(nodeId=key, matrixRowMajor=m))
    return routes, local, base


def verify(server, installation):
    job = load(EXAMPLE / "nested-job.json")
    example = load(EXAMPLE / "reference-nested.json")
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=90) as send:
        manifest, _, _ = prepare(Path(temp) / "nested")
        layout = dict(job["layout"], manifestSha256=sha256(manifest.read_bytes()).hexdigest())

        def call(name, **options):
            args = dict(path=str(manifest), layout=layout, **options)
            reply = send("tools/call", dict(name=name, arguments=args))
            text = reply["content"][0]["text"]
            if reply.get("isError"):
                raise ValueError(text[:160])
            return json.loads(text)

        preview = call("preview_machine_layout")
        for sample in load(EXAMPLE / "reference-points.json"):
            routes, local, base = verify_case(preview, job, sample, example)
            fixed = job["fixedNodeIds"]
            old = call("localize_milling_poses", basePoses=base, fixedNodeIds=fixed)["poses"]
            mismatch = [route["target"] for route, a, b in zip(routes, local["placements"], old["placements"],
                                                               strict=True) if a != b]
            if mismatch != ["X", "Z", "Y", "Y", "X", "X", "Z"]:
                raise ValueError("Legacy localization negative control changed")
            try:
                localize(routes, sample["referencePoints"], example["assemblyPoses"], explicit=old)
            except ValueError as exc:
                if str(exc) != "REFERENCE_CONFLICT":
                    raise
            else:
                raise ValueError("Legacy poses accepted with shifted axes")
            # This call checks the image plan only. The legacy server has no reference points.
            plan = call("check_milling_export", poses=local, fixedNodeIds=fixed,
                        allowEmptyAxes=job["allowEmptyAxes"])
            if not plan["inputsAccepted"] or plan["blockers"]:
                raise ValueError("Image plan rejected")
            for route, pose, row in zip(routes, local["placements"], plan["assignments"], strict=True):
                status = "EMPTY_AXIS" if row["nodeId"] == "/Items/2" else "ok"
                if any(row[k] != v for k, v in dict(route, **pose, status=status).items()):
                    raise ValueError("Image plan changed")
            print(sample["comment"], "8 placements, 5 Fixed, empty X, 28 vertices, 7 legacy differences")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path)
    args = parser.parse_args()
    verify(args.server.resolve(strict=True), args.installation.resolve(strict=True))
