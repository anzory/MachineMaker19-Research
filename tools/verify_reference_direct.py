"""Cross-check Research PR #1 comment 7697776710 with a direct empty X and rotated Z."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_base_points import TOLERANCE, saved_points, tetrahedron
from verify_layout import EXAMPLE, load, stdio_session
from verify_nested_layout import EMPTY, prepare
from verify_reference_layout import transform
from verify_reference_points import POINTS, pose


def verify(server, installation, cam):
    sample = load(EXAMPLE / "reference-points.json")[0]
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / "input"
        manifest, doc, raw = prepare(source)
        head = "images/head.osd"
        raw[head] = tetrahedron(POINTS["Z"])
        (source / head).write_bytes(raw[head])
        doc["nodes"] = [dict(id="", parent=None, name="X", model=EMPTY),
                        dict(id="/Items/0", parent="", name="Z", model=head)]
        doc["models"] = [dict(path=p, sha256=sha256(raw[p]).hexdigest(), ch="not_requested") for p in (EMPTY, head)]
        manifest.write_bytes(json.dumps(doc).encode())
        layout = dict(nodes=load(EXAMPLE / "nested-job.json")["layout"]["nodes"],
                      bindings=[dict(nodeId="/Items/0", target="Z"), dict(nodeId="", target="X")],
                      manifestSha256=sha256(manifest.read_bytes()).hexdigest())
        assembly = dict(frame="assembly-zero", units="mm", placements=[
            dict(nodeId="/Items/0", matrixRowMajor=pose([140, -49, 545], rotated=True)),
            dict(nodeId="", matrixRowMajor=pose(sample["referencePoints"]["tableCenter"]))])
        base = dict(path=str(manifest), layout=layout)
        args = dict(base, referencePoints=sample["referencePoints"], assemblyPoses=assembly)
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=60) as send:
            def call(name, request, reject=False):
                reply = send("tools/call", dict(name=name, arguments=request))
                text = reply["content"][0]["text"]
                if reject and reply.get("isError") and text.endswith("REFERENCE_CONFLICT"):
                    return
                if reject or reply.get("isError"):
                    raise ValueError(f"{name} unexpected result: {text[:150]}")
                return json.loads(text)

            poses = call("localize_assembly_poses", args)["poses"]
            original = poses["placements"][1]["matrixRowMajor"]
            if original != pose([15, -9, 20], rotated=True) or transform(original, (2, 3, 5)) != (12, -7, 25):
                raise ValueError("Unexpected Z")
            for index in (1, 0):
                changed = deepcopy(poses)
                row = changed["placements"][index]
                if index:
                    row["matrixRowMajor"] = pose([15, -9, 20])
                    if transform(row["matrixRowMajor"], (2, 3, 5)) != (17, -6, 25):
                        raise ValueError("Rotation control")
                else:
                    row["matrixRowMajor"][3] += 1
                diffs = [abs(x-y) for x, y in zip(poses["placements"][index]["matrixRowMajor"],
                                                  row["matrixRowMajor"], strict=True) if x != y]
                if diffs != [1] * (4 if index else 1):
                    raise ValueError("Unexpected differences")
                opts = dict(poses=changed, allowEmptyAxes=["X"])
                local = call("check_milling_export", dict(base, **opts))
                if not local["inputsAccepted"] or local["assignments"][0]["status"] != "EMPTY_AXIS":
                    raise ValueError("Legacy validation failed")
                for name in ("check_milling_export", "create_milling_draft"):
                    call(name, dict(args, **opts), reject=True)
            if set(root.iterdir()) != {source}:
                raise ValueError("Unexpected output")
            draft = call("create_milling_draft", dict(args, poses=poses, allowEmptyAxes=["X"]))
            folder = Path(draft["xml"]).parent / "Images"
            first = saved_points((folder / "Z.osd").read_bytes(), [])[0]
            if (draft["imageCount"] != 2 or not draft["readBack"] or saved_points((folder / "X.osd").read_bytes(), [])
                    or not all(abs(x-y) <= TOLERANCE for x, y in zip(first, (12, -7, 25), strict=True))):
                raise ValueError("Unexpected direct draft")
            print("Direct X/Z: 4 rotation and 1 empty-X differences rejected, valid vertex restored", first)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("server", "installation", "cam"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
