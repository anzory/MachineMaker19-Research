"""Compare two new nested drafts for explicitly selected table centres, without launching the editor."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

from verify_base_points import saved_points
from verify_fixed_transfer import snapshot
from verify_layout import EXAMPLE, load, stdio_session
from verify_machine_card import bitmap
from verify_milling_files import verify_inventory
from verify_milling_files_mcp import check
from verify_milling_worker import split_pose
from verify_nested_layout import prepare
from verify_reference_draft import verify_output
from verify_reference_layout import localize
from verify_reference_points import ZERO, add, sub
from verify_reference_recheck import TOLERANCE, axis_y, compare_axis_y
from verify_reference_recheck_mcp import TOOL, check_report
from verify_step_fixed_pin import call


def require_delta(actual, wanted):
    if not all(abs(v) <= 1e-12 for v in sub(actual, wanted)):
        raise ValueError(f"Unexpected offset {actual}, expected {wanted}")


def compare_images(routes, a, b, delta):
    changed, unchanged, errors = [], [], []
    for row in routes:
        key = row["image"]
        on_table = row["target"] in ("Y", "X")
        first, second = [((xml.parent / key).read_bytes(), offset if on_table else ZERO)
                         for xml, offset in (a, b)]
        body, m, start = split_pose(first[0])
        other, n, position = split_pose(second[0])
        if body != other or start is None or start != position or m is None or n is None:
            raise ValueError("OSD payload changed outside Matrix")
        if on_table:
            changed.append(key)
            require_delta(sub(n[3:12:4], m[3:12:4]), sub(ZERO, delta))
            if any(m[i] != n[i] for i in range(16) if i not in (3, 7, 11)):
                raise ValueError("Non-translation elements changed")
        else:
            unchanged.append(key)
            if first[0] != second[0]:
                raise ValueError("Base or Z image changed")
        before, after = saved_points(first[0], []), saved_points(second[0], [])
        if (not before) != (key == "Images/X.osd"):
            raise ValueError("Expected only the direct X image to have no vertices")
        for p, q in zip(before, after, strict=True):
            world = add(p, first[1])
            errors.extend(abs(v) for v in sub(add(q, second[1]), world))
            # Arithmetic control only. Keep the old image and change just its parent offset.
            require_delta(sub(add(p, second[1]), world), delta if on_table else ZERO)
    if (len(errors) != 252 or not all(v <= TOLERANCE for v in errors)
            or len(changed) != 5 or len(unchanged) != 3):
        raise ValueError("Unexpected Base geometry or affected branch")
    print("Changed", sorted(changed), "unchanged", sorted(unchanged), "Base max difference", max(errors))
    return sorted(changed)


def verify(server, installation, cam):
    control, = [c for c in load(EXAMPLE / "reference-recheck.json")["cases"] if c["id"] == "rounded"]
    exact = control["referencePoints"]
    # Independent test input, not a rule for rounding user coordinates.
    selected = dict(exact, tableCenter=[-35.12, 85.13, 75.89])
    delta = control["delta"]
    require_delta(sub(selected["tableCenter"], exact["tableCenter"]), delta)
    samples = [dict(comment=name, referencePoints=ref, workpieceBase=control[key])
               for name, ref, key in (("exact", exact, "expected"), ("selected", selected, "actual"))]
    job = load(EXAMPLE / "nested-job.json")
    assembly = load(EXAMPLE / "reference-nested.json")["assemblyPoses"]
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        manifest, _, raw = prepare(root / "input")
        bmp = bitmap()
        (manifest.parent / "Preview.bmp").write_bytes(bmp)
        original = snapshot(root / "input")
        layout = dict(job["layout"], manifestSha256=sha256(manifest.read_bytes()).hexdigest())
        shared = dict(path=str(manifest), layout=layout, fixedNodeIds=job["fixedNodeIds"], assemblyPoses=assembly)
        env = dict(MM19_HOME=str(installation), MM_CAM_EXE=str(cam), TEMP=temp, TMP=temp, TMPDIR=temp)
        outputs, requests = [], []
        with patch.dict(os.environ, env), stdio_session(server, installation, timeout=100) as send:
            for ref in (exact, selected):
                args = dict(shared, referencePoints=ref)
                poses = call(send, "localize_assembly_poses", args)["poses"]
                if poses != localize(job["expected"], ref, assembly):
                    raise ValueError("Incorrect localization")
                requests.append(dict(args, poses=poses, allowEmptyAxes=["X"],
                                     card=dict(image="Preview.bmp", sha256=sha256(bmp).hexdigest())))
            for current, other in (requests, requests[::-1]):
                for tool in ("check_milling_export", "create_milling_draft"):
                    call(send, tool, dict(current, poses=other["poses"]), "REFERENCE_CONFLICT")
            if list(root.rglob("MM_*.xml")):
                raise ValueError("Mixed poses left output")
            for sample, request in zip(samples, requests, strict=True):
                plan = call(send, "check_milling_export", request)
                if not plan["inputsAccepted"] or plan["reference"]["axisY"] != sample["workpieceBase"]:
                    raise ValueError("Preflight failed")
                draft = call(send, "create_milling_draft", request)
                verify_output(root, draft, sample, plan["assignments"], raw, assembly, bmp)
                verify_inventory(draft, [r["image"] for r in job["expected"]], True)
                xml = Path(draft["xml"])
                digest, = [r["sha256"] for r in draft["inventory"]["files"] if r["path"] == xml.name]
                data = xml.read_bytes()
                offset = axis_y(ET.fromstring(data))
                if sha256(data).hexdigest() != digest or list(offset) != sample["workpieceBase"]:
                    raise ValueError("Unexpected AxisY or XML digest")
                for ref in (exact, selected):
                    expected = compare_axis_y(ref, offset)
                    same = sample["referencePoints"] == ref
                    if expected["componentMatches"] != [same]*3:
                        raise ValueError("Wrong reference decision")
                    wanted = ZERO if same else delta if ref == exact else sub(ZERO, delta)
                    require_delta(expected["delta"], wanted)
                    report = call(send, TOOL, dict(path=str(xml), referencePoints=ref))
                    check_report(report, expected, digest)
                outputs.append((xml, offset, draft["inventory"]))
            (a, first, saved), (b, second, current) = outputs
            if a == b or a.name == b.name:
                raise ValueError("Expected two independent drafts")
            require_delta(sub(second, first), delta)
            changes = compare_images(job["expected"], (a, first), (b, second), delta)
            check(send, b.parent, saved, dict(matches=False, missing=[a.name], changed=changes, extra=[b.name]))
            for xml, inventory in ((a, saved), (b, current)):
                check(send, xml.parent, inventory, dict(matches=True, missing=[], changed=[], extra=[]))
        if set(root.rglob("MM_*.xml")) != {a, b} or original != snapshot(root / "input"):
            raise ValueError("Changed inputs or unexpected output")
        print("Workpiece shift (mm)", sub(second, first), "Tool unchanged, four pose conflicts rejected")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("server", "installation", "cam"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in vars(args).values()))
