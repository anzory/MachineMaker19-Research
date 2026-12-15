"""Build, reopen and check a synthetic Swiss Type A package with CH on MachineMaker 19."""

import argparse
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from prepare_swiss_hulls import prepare
from swiss_split_pose_checks import check_poses
from verify_exchange import stdio_session
from verify_swiss_osd_assembly import digest, read_artifact
from verify_swiss_osd_package import call, require
from verify_swiss_split_machine import verify as build_split


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, indent=2, allow_nan=False)


def reopen(root, assembly, hulls):
    job = root / "load-input.json"
    save(job, dict(assembly=assembly, hulls=hulls))
    probe = Path(__file__).with_name("Probe-SwissSplitHulls.ps1").resolve()
    process = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-File", probe, job],
                             cwd=root, stdout=subprocess.PIPE, timeout=90, check=True,
                             creationflags=subprocess.CREATE_NO_WINDOW)
    result = json.loads(process.stdout)
    save(root / "machine-core.json", result)
    return result


def compare_files(package, audit, hulls, loaded, assembly):
    require(audit["complete"] and audit["imageComparison"]["matches"] and audit["xmlAxisComparison"]["matches"]
            and audit["xmlAxisComparison"]["comparedFields"] == 27 and audit["imageComparison"]["matchedCount"] == 10,
            "Incomplete MCP audit")
    rows = {r["parentId"]: r for r in hulls["rows"]}
    links = {r["parentId"]: r for r in audit["links"]}
    require(len(rows) == len(audit["links"]) == 10 and rows.keys() == links.keys(), "Unexpected body list")
    images = {r["role"]: r for r in loaded["nodes"]}
    matrices = {r["parentId"]: r["localMatrixRowMajor"]
                for key in ("images", "nodeImages", "spindleImages") for r in assembly[key]}
    for node, row in rows.items():
        link = links[node]
        image = images["Base" if node == "Schema" else node.removeprefix("Axis")]
        require(image["osdMatrix"] == matrices[node], node + " OSD placement")
        for kind in ("osd", "ch"):
            ref = row[kind + "Reference"]
            require(link[kind]["status"] == "ok" and link[kind]["reference"] == ref
                    and digest(read_artifact(package / ref)) == row[kind + "Sha256"] == link[kind]["sha256"], node)
        stats = row["chStats"]
        for field in ("Version", "Mode", "Hulls", "Vertices", "Triangles"):
            key = "Count" if field == "Hulls" else field
            require(stats[field] == image["ch" + key] == link["ch"]["hullData"][field.lower()], node + field)
        require(image["osdVersion"] == 2 and image["vertices"] == 3 * link["osd"]["surfaceTriangles"],
                node + " OSD mesh")


def verify(server, root):
    install = Path(os.environ["ProgramData"]) / "Sprut Technology/SprutCAM/Version 19/MachineMaker"
    cam = Path(os.environ["ProgramFiles"]) / "Sprut Technology/SprutCAM 19/Bin64/sc.exe"
    require(json.loads((cam.parents[1] / "product.json").read_bytes())["version"] == "19.11.0", "CAM version")
    with patch.dict(os.environ, MM_CAM_EXE=str(cam)):
        build_split(server, install, root, linear_limits=True)
    receipt = root / "swiss-osd-assembly.json"
    assembly = json.loads(read_artifact(receipt))
    package = root / "TypeA19"
    with patch.dict(os.environ, TMP=str(root / "tmp"), TEMP=str(root / "temp"), TMPDIR=str(root / "temp")):
        hulls = prepare(receipt, install, package)
        loaded = reopen(root, assembly, hulls)
        poses = check_poses(loaded["nodes"], loaded["cases"])
        cases = {case["name"]: case["poses"] for case in loaded["cases"]}
        xml = package / (assembly["id"] + ".xml")
        sha = digest(read_artifact(xml))
        require(sha == loaded["xmlSha256"], "Unexpected saved XML")
        args = dict(assembly["headAuditArguments"], path=str(xml), sourceSha256=sha)
        pins = {row["parentId"]: row for row in hulls["rows"]}

        def body(role):
            node = "Axis" + role
            return dict(nodeId=node, osdSha256=pins[node]["osdSha256"], chSha256=pins[node]["chSha256"],
                        separatedToBase=cases["Separated"][role], overlapToBase=cases["Overlap"][role])

        with stdio_session(server, root / "absent") as send:
            audit = call(send, "audit_machine_files", **args)
            save(root / "audit.json", audit)
            compare_files(package, audit, hulls, loaded, assembly)
            pair = call(send, "check_ch_pair", path=str(xml), sourceSha256=sha,
                        firstBody=body("X1"), secondBody=body("Y2"), toleranceMm=0.001)
            save(root / "pair.json", pair)
            require(pair["matches"] and pair["separation"]["status"] == "separated"
                    and pair["overlap"]["status"] == "overlap", "Unexpected X1/Y2 result")
    require(digest(read_artifact(xml)) == sha, "XML changed during audit")
    summary = dict(xmlSha256=sha, filesComplete=True, machineCoreReloaded=True, **poses,
                   hulls=sum(r["chCount"] for r in loaded["nodes"]), pair=["AxisX1", "AxisY2"],
                   separatedProjectionMm=pair["separation"]["projectionMm"],
                   overlapProjectionMm=pair["overlap"]["projectionMm"], camVerified=False,
                   motionChecked=False, editorVerified=False, camCollisionChecked=False)
    save(root / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("serverDll", type=Path)
    parser.add_argument("newScratch", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.serverDll.resolve(strict=True), args.newScratch.resolve())))
