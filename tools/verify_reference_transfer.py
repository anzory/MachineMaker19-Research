"""Write a synthetic reference draft in 20, relocate it and read it independently on 19 and 20."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import copytree
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_editor_mcp import check_version
from verify_fixed_transfer import read_copy, snapshot
from verify_layout import EXAMPLE, load, stdio_session
from verify_machine_card import bitmap
from verify_nested_layout import prepare
from verify_reference_draft import verify_geometry, verify_output
from verify_reference_layout import localize


def prepare_transfer(server, installation, cam, source, published, *, editor_version="20.0.1.7", on_created=None):
    job = load(EXAMPLE / "nested-job.json")
    assembly = load(EXAMPLE / "reference-nested.json")["assemblyPoses"]
    ref = dict(frame="assembly-zero", units="mm", spindleFace=[125, -40, 525],
               tableCenter=[-35.123456789, 85.125, 75.88888888888])
    center = [-160.123456789, 125.125, -449.11111111112]
    sample = dict(comment="reference transfer", referencePoints=ref, workpieceBase=center)
    bmp = bitmap()
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        manifest, doc, raw = prepare(root / "input")
        if published:
            checksums = (EXAMPLE / "reference-mcp20.sha256").read_bytes()
            if sha256(checksums).hexdigest() != "1435046d5ad6b8667a511dcb21cb505dc797b1d3ed3732067fe30935f81a9e0c":
                raise ValueError("Unrecognized digest list")
            hashes = {line[66:]: line[:64] for line in checksums.decode("ascii").splitlines()}
            fixture = EXAMPLE / "reference-mcp20"
            if snapshot(fixture) != hashes or snapshot(copytree(fixture, source)) != hashes:
                raise ValueError("Unrecognized reference fixture")
            id_ = "MM_772a45664eec40bfb518478b5682f5f9"
            guid = "{75ca074a-22b8-476b-b9d0-601a2bc90a88}"
            models = {n["id"]: n["model"] for n in doc["nodes"]}
            poses = localize(job["expected"], ref, assembly)
            rows, plan = [], {}
            for route, pose in zip(job["expected"], poses["placements"], strict=True):
                key = route["fixedId"] or route["target"]
                model = models[route["nodeId"]]
                rows.append(dict(route, model=model, matrixRowMajor=pose["matrixRowMajor"],
                                 status="EMPTY_AXIS" if key == "X" else "ok"))
                plan[key] = dict(source=Path(model).stem.title(), matrix=pose["matrixRowMajor"])
            error = verify_geometry(source / (id_ + ".xml"), guid, sample, rows, raw, assembly, bmp)
            return dict(id=id_, guid=guid, hashes=hashes, bitmapPresent=True, axisY=center), plan, error
        (manifest.parent / "Preview.bmp").write_bytes(bmp)
        layout = dict(job["layout"], manifestSha256=sha256(manifest.read_bytes()).hexdigest())
        shared = dict(path=str(manifest), layout=layout, fixedNodeIds=job["fixedNodeIds"],
                      assemblyPoses=assembly, referencePoints=ref)
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=90) as send:
            def call(name, args):
                response = send("tools/call", dict(name=name, arguments=args))
                text = response["content"][0]["text"]
                if response.get("isError"):
                    raise ValueError(text[:160])
                return json.loads(text)

            poses = call("localize_assembly_poses", shared)["poses"]
            if poses != localize(job["expected"], ref, assembly):
                raise ValueError("Unexpected local matrices")
            args = dict(shared, poses=poses, allowEmptyAxes=["X"],
                        card=dict(image="Preview.bmp", sha256=sha256(bmp).hexdigest()))
            report = call("check_milling_export", args)
            if not report["inputsAccepted"] or report["reference"]["axisY"] != center:
                raise ValueError("Preflight failed")
            draft = call("create_milling_draft", args)

        check_version(draft, root, editor_version, True)
        error = verify_output(root, draft, sample, report["assignments"], raw, assembly, bmp)
        xml = Path(draft["xml"])
        text = xml.read_text(encoding="utf-8-sig")
        if re.search(r"(?i)[a-z]:[\\/]|\\\\|file:|/users/|AppData|ProgramData|<!DOCTYPE", text):
            raise ValueError("Unexpected path or external reference")
        models = {n["id"]: n["model"] for n in doc["nodes"]}
        plan = {}
        for route, row, pose in zip(job["expected"], report["assignments"], poses["placements"], strict=True):
            if (any(route[k] != row[k] for k in ("nodeId", "target", "image", "fixedId"))
                    or row["model"] != models[route["nodeId"]] or row["matrixRowMajor"] != pose["matrixRowMajor"]):
                raise ValueError("Route mismatch")
            key = row["fixedId"] or row["target"]
            plan[key] = dict(source=Path(row["model"]).stem.title(), matrix=pose["matrixRowMajor"])
        hashes = snapshot(xml.parent)
        if set(hashes) != {xml.name, "Preview.bmp", *(f"Images/{key}.osd" for key in plan)}:
            raise ValueError("Unexpected files")
        if on_created is not None:
            on_created(draft, ref, report["assignments"])
        copytree(xml.parent, source)
        if snapshot(source) != hashes:
            raise ValueError("Private source mismatch")
        return dict(id=draft["id"], guid=draft["guid"], hashes=hashes, bitmapPresent=True, axisY=center), plan, error


def verify(server, readers, keep, published):
    if keep is not None and keep.exists():
        raise ValueError("Use a new empty destination name")
    with TemporaryDirectory() as temp:
        source = Path(temp).resolve() / "source"
        # The temporary input and worker output have both been removed before any independent load.
        job, plan, error = prepare_transfer(server, *readers["20"], source, published)
        for version, (installation, cam) in readers.items():
            read_copy(server, source, job, plan, error, "20", version, installation, cam)
        if keep is not None:
            copytree(source, keep)
            if snapshot(keep) != job["hashes"]:
                raise ValueError("Retained copy mismatch")
        print(json.dumps(job, indent=2, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    for version in ("19", "20"):
        for key in ("installation", "cam"):
            parser.add_argument(key + version, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--keep", type=Path, help="Retain only the ten verified files in a new directory")
    mode.add_argument("--published", action="store_true", help="Read only the exact pinned fixture")
    args = parser.parse_args()
    readers = {v: tuple(getattr(args, k + v).resolve(strict=True) for k in ("installation", "cam"))
               for v in ("19", "20")}
    verify(args.server.resolve(strict=True), readers, args.keep, args.published)
