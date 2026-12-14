"""Cross-check fixed images in independent worker and MCP drafts. Does not launch CAM."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copytree
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import SLIDE, compare_points, tetrahedron
from verify_fixed_empty import SHARED, DIRECT, EMPTY, MATRIX
from verify_fixed_groups import inputs
from verify_fixed_images import check_xml
from verify_fixed_plan import plan_images
from verify_layout import EXAMPLE, load, stdio_session
from verify_milling_files import verify_inventory
from verify_milling_worker import check_image, split_pose


def verify(server, installation, cam_exe, keep=None):
    if keep is not None and keep.exists():
        raise ValueError("A new destination is required")
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        (root / "images").mkdir()
        path = root / "case.mm.json"
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam_exe), TEMP=temp, TMP=temp, TMPDIR=temp)
        identities = set()

        def prepare(doc, mesh):
            for m in doc["models"]:
                data = mesh[m["path"]]
                m["sha256"] = sha256(data).hexdigest()
                (root / m["path"]).write_bytes(data)
            path.write_bytes(json.dumps(doc).encode())

        def call(name, job, reject=False):
            result = send("tools/call", dict(name=name, arguments=job))
            text = result["content"][0]["text"]
            if reject:
                if not result.get("isError") or text.rsplit(": ", 1)[-1] != "MILLING_INPUT_REJECTED":
                    raise ValueError(text[:160])
                return
            if result.get("isError"):
                raise ValueError(text[:160])
            return json.loads(text)

        def run(job, reject=False):
            originals = {p: p.read_bytes() for p in (path, *(root / "images").iterdir())}
            if not reject:
                report = call("check_milling_export", job)
                if not report["inputsAccepted"]:
                    raise ValueError(report["blockers"])
                empty = [r["nodeId"] for r in report["assignments"] if r["status"] == "EMPTY_AXIS"]
                routes = plan_images(report, job["fixedNodeIds"], job.get("allowEmptyAxes", []), empty)
                direct = {a["target"] for a in routes if not a["fixedId"]}
                children = [a["fixedId"] for a in routes if a["fixedId"]]
                expected = {p["nodeId"]: p["matrixRowMajor"] for p in job["poses"]["placements"]}
            for stdio in (False, True):
                before = set(root.iterdir())
                if stdio:
                    result = call("create_milling_draft", job, reject)
                else:
                    proc = subprocess.run(["dotnet", str(server), "--milling-worker"], capture_output=True,
                                          input=json.dumps(job).encode(), timeout=65)
                    if reject:
                        if not proc.returncode or proc.stderr.strip() != b"MILLING_INPUT_REJECTED":
                            raise ValueError((proc.returncode, proc.stderr[:160]))
                    else:
                        if proc.returncode:
                            raise ValueError(proc.stderr[:160])
                        result = json.loads(proc.stdout)
                if any(p.read_bytes() != data for p, data in originals.items()):
                    raise ValueError("A source changed")
                if reject:
                    if before != set(root.iterdir()):
                        raise ValueError("Rejected job left output")
                    continue
                xml = Path(result["xml"]).resolve(strict=True)
                output = xml.parent.parent if stdio else xml.parent
                if (output.parent != root or set(root.iterdir()) - before != {output}
                        or not result["readBack"] or result["imageCount"] != len(routes)
                        or result["id"] in identities or result["guid"] in identities):
                    raise ValueError("Unexpected draft or duplicate identity")
                identities.update([result["id"], result["guid"]])
                if stdio and any(result[k] for k in ("camVerified", "motionChecked", "chChecked")):
                    raise ValueError("Unexpected CAM claim")
                verify_inventory(result, [r["image"] for r in routes], False)
                machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
                if (xml.stem != result["id"] or machine.get("ID") != xml.stem
                        or machine.find("GUID").get("DefaultValue") != result["guid"]):
                    raise ValueError("Unexpected machine identity")
                chains = check_xml(machine, children, direct)
                images = {}
                for route, row in zip(routes, report["assignments"], strict=True):
                    if any(row[k] != v for k, v in route.items()):
                        raise ValueError("Plan mismatch")
                    data = originals[root / row["model"]]
                    raw = (xml.parent / route["image"]).read_bytes()
                    pose = expected[row["nodeId"]]
                    if not check_image(raw, split_pose(data)[0], pose):
                        raise ValueError("Missing pose")
                    if data != EMPTY:
                        compare_points(raw, chains[row["target"]], row["target"], SLIDE, pose)
                    images[route["image"]] = raw
                if (len(set(images.values())) != len(routes)
                        or set((xml.parent / "Images").iterdir()) != {xml.parent / name for name in images}):
                    raise ValueError("Unexpected files or merged poses")
                if not stdio:
                    reference = images
                elif images != reference:
                    raise ValueError("Worker and MCP differ")
            if not reject:
                return xml.parent

        data = tetrahedron(SLIDE)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=360) as send:
            for count in (9, 64, 65):
                source = split_pose(data)[0] if count == 9 else data
                doc, layout, poses = inputs(count, source)
                prepare(doc, {SHARED: source})
                ids = [n["id"] for n in doc["nodes"] if n["model"]]
                job = dict(path=str(path), layout=layout, poses=poses, fixedNodeIds=ids[::-1])
                run(job, reject=count == 65)
                if count != 65:
                    run(dict(job, fixedNodeIds=ids[3:]))
            fixture = load(EXAMPLE / "fixed-example.json")
            doc = load(EXAMPLE / "example.mm.json")
            doc["diagnostics"] = []
            for b in fixture["layout"]["bindings"]:
                b["target"] = "X"
            job = dict(path=str(path), layout=fixture["layout"], poses=load(EXAMPLE / "poses.json"),
                       fixedNodeIds=fixture["fixedNodeIds"], allowEmptyAxes=["X"])
            prepare(doc, {SHARED: data, DIRECT: EMPTY})
            run(dict(job, fixedNodeIds=[]), True)
            run(dict(job, fixedNodeIds=job["fixedNodeIds"][:1]), True)
            run(dict(job, allowEmptyAxes=[]), True)
            run(dict(job, fixedNodeIds=["/Items/9"]), True)
            (root / SHARED).write_bytes(split_pose(data)[0])
            run(job, True)
            prepare(doc, {SHARED: EMPTY, DIRECT: data})
            run(job, True)
            prepare(doc, {SHARED: data, DIRECT: EMPTY + MATRIX})
            run(job, True)
            prepare(doc, {SHARED: data, DIRECT: EMPTY})
            last = run(job)
            if keep is not None:
                copytree(last, keep)
                for source in last.rglob("*"):
                    if source.is_file() and source.read_bytes() != (keep / source.relative_to(last)).read_bytes():
                        raise ValueError("Copied draft changed")
                saved, = keep.glob("*.xml")
                print("Local copy:", saved)
        print(f"Fixed drafts: {len(identities)//2} outputs, 16 rejections, worker and stdio matched")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--keep", type=Path, help="Keep the final verified empty X draft in a new directory")
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)), keep=args.keep)
