"""Check release metadata in fresh MCP and worker drafts against installed PlayerSettings."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_editor_version import identify
from verify_layout import EXAMPLE, load, stdio_session
from verify_nested_layout import prepare
from verify_reference_draft import verify_output


def check_version(draft, root, version, via_stdio):
    xml = Path(draft["xml"]).resolve(strict=True)
    if (not xml.is_relative_to(root) or not draft["readBack"] or draft["editorVersion"] != version
            or xml.stem != draft["id"]):
        raise ValueError("Incorrect worker result")
    if via_stdio and (draft["editorVersionStatus"] != "written" or draft["editorVerified"] is not False):
        raise ValueError("Incorrect editor verification status")
    doc = ET.parse(xml)
    machine, = doc.getroot().findall("SCType[@Type='AbstractMachine']")
    tag, = doc.findall(".//SCType[@ID='MachineMakerVersion']")
    if (machine.find("SCType[@ID='MachineMakerVersion']") is not tag
            or tag.get("DefaultValue") != version or tag.get("Type") != "String"
            or tag.get("Enabled") != "False" or tag.get("IsNightBuildVersion") != "False"):
        raise ValueError("Incorrect editor version tag")
    return {f.name: sha256(f.read_bytes()).digest() for f in (xml.parent / "Images").glob("*.osd")}


def verify(server, installation, cam):
    version = identify(installation)["bundleVersion"]
    sample = load(EXAMPLE / "reference-points.json")[0]
    assembly = load(EXAMPLE / "reference-nested.json")["assemblyPoses"]
    job = load(EXAMPLE / "nested-job.json")
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        path, _, raw = prepare(root / "input")
        bmp = (EXAMPLE / "card-selective20/Preview.bmp").read_bytes()
        (path.parent / "Preview.bmp").write_bytes(bmp)
        layout = dict(job["layout"], manifestSha256=sha256(path.read_bytes()).hexdigest())
        shared = dict(path=str(path), layout=layout, fixedNodeIds=job["fixedNodeIds"])
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=100) as send:
            def call(name, args):
                response = send("tools/call", dict(name=name, arguments=args))
                text = response["content"][0]["text"]
                if response.get("isError"):
                    raise ValueError(f"{name}: {text[:160]}")
                return json.loads(text)

            for reference in (False, True):
                if reference:
                    args = dict(shared, referencePoints=sample["referencePoints"], assemblyPoses=assembly)
                    local = call("localize_assembly_poses", args)
                    args["card"] = dict(image="Preview.bmp", sha256=sha256(bmp).hexdigest())
                else:
                    args = shared.copy()
                    local = call("localize_milling_poses", dict(shared, basePoses=job["basePoses"]))
                args.update(poses=local["poses"], allowEmptyAxes=["X"])
                checked = call("check_milling_export", args)
                if not checked["inputsAccepted"]:
                    raise ValueError("Preflight failed")
                if not reference:
                    # An extra field may not select a different build in the worker.
                    bad = dict(args, editorVersion="99.0.0.0")
                    reject = subprocess.run(["dotnet", server, "--milling-worker"], input=json.dumps(bad).encode(),
                                            cwd=temp, capture_output=True, timeout=30)
                    if (reject.returncode != 1 or reject.stdout or reject.stderr.strip() != b"MILLING_INPUT_REJECTED"
                            or set(root.iterdir()) != {path.parent}):
                        raise ValueError("Unexpected override handling")
                worker = subprocess.run(["dotnet", server, "--milling-worker"], input=json.dumps(args).encode(),
                                        capture_output=True, cwd=temp, timeout=45, check=True)
                first = check_version(json.loads(worker.stdout), root, version, False)
                draft = call("create_milling_draft", args)
                second = check_version(draft, root, version, True)
                if len(first) != 8 or first != second:
                    raise ValueError("Worker and stdio image digests differ")
                if reference:
                    verify_output(root, draft, sample, checked["assignments"], raw, assembly, bmp)
                print(version, "reference" if reference else "default", "2 tags, 8 matching OSD digests")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
