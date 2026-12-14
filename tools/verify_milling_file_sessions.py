"""Cross-check saved inventories and reference points after the writer and its files are gone."""
import argparse
import json
import os
from pathlib import Path
from shutil import copyfile, copytree, ignore_patterns
from tempfile import TemporaryDirectory
from unittest.mock import patch

from verify_fixed_transfer import snapshot
from verify_layout import stdio_session
from verify_milling_files import compare, parse, verify_inventory
from verify_milling_files_mcp import check
from verify_reference_recheck import compare_axis_y
from verify_reference_recheck_mcp import TOOL, check_report
from verify_reference_transfer import prepare_transfer


def transfer(server, installation, cam, root, version):
    root.mkdir()
    folder = root / "Полная копия"
    inventory = root / "inventory.json"
    points = root / "referencePoints.json"
    original = []

    def save(draft, ref, assignments):
        verify_inventory(draft, [row["image"] for row in assignments], True)
        original.append(Path(draft["xml"]).parent)
        for path, data in ((inventory, draft["inventory"]), (points, ref)):
            with path.open("x", encoding="utf-8", newline="\n") as out:
                json.dump(data, out, sort_keys=True, indent=2, allow_nan=False)
                out.write("\n")

    job, _, _ = prepare_transfer(server, installation, cam, folder, False,
                                 editor_version=version, on_created=save)
    if len(original) != 1 or original[0].exists():
        raise ValueError("Original writer folder still present")
    # Read the saved JSON instead of recomputing the inventory from the copies.
    saved = parse(inventory.read_bytes())
    ref = json.loads(points.read_bytes())
    hashes = job["hashes"]
    if {r["path"]: r["sha256"] for r in saved["files"]} != hashes or len(hashes) != 10:
        raise ValueError("Unexpected serialized inventory")
    for label, skip in (("Без X", "X.osd"), ("Без карточки", "Preview.bmp")):
        copytree(folder, root / label, ignore=ignore_patterns(skip))
    return dict(root=root, saved=saved, ref=ref, xml=job["id"] + ".xml", hashes=hashes, axis=job["axisY"])


def verify_points(send, folder, source, change=False, xml_hash=None):
    ref = source["ref"]
    if change:
        table = ref["tableCenter"].copy()
        table[1] += 1
        ref = dict(ref, tableCenter=table)
    expected = compare_axis_y(ref, source["axis"])
    if expected["delta"] != [0, -1 if change else 0, 0]:
        raise ValueError("Unexpected reference control")
    args = dict(path=str(folder / source["xml"]), referencePoints=ref)
    reply = send("tools/call", dict(name=TOOL, arguments=args))
    text = reply["content"][0]["text"]
    if reply.get("isError"):
        raise ValueError(text[:160])
    check_report(json.loads(text), expected, xml_hash or source["hashes"][source["xml"]])


def copy_other_xml(source, other):
    # Put the other writer's unmodified XML under the expected name in a new temporary folder.
    folder = source["root"] / "Другой XML"
    copytree(source["root"] / "Полная копия", folder, ignore=ignore_patterns("*.xml"))
    copyfile(other["root"] / "Полная копия" / other["xml"], folder / source["xml"])


def verify_copies(send, source, other):
    for name, absent in (("Полная копия", []), ("Без X", ["Images/X.osd"]), ("Без карточки", ["Preview.bmp"])):
        folder = source["root"] / name
        expected = dict(matches=not absent, missing=absent, changed=[], extra=[])
        if compare(folder, source["saved"]) != expected:
            raise ValueError("Unexpected private copy")
        check(send, folder, source["saved"], expected)
        verify_points(send, folder, source)
        if not absent:
            verify_points(send, folder, source, change=True)
            different = dict(matches=False, missing=[other["xml"]], changed=[], extra=[source["xml"]])
            if compare(folder, other["saved"]) != different:
                raise ValueError("Cross-version file differences extend beyond XML names")
            check(send, folder, other["saved"], different)
            check(send, folder, source["saved"], expected)
    folder = source["root"] / "Другой XML"
    expected = dict(matches=False, missing=[], changed=[source["xml"]], extra=[])
    if compare(folder, source["saved"]) != expected:
        raise ValueError("Swapped XML not detected")
    check(send, folder, source["saved"], expected)
    verify_points(send, folder, source, xml_hash=other["hashes"][other["xml"]])


def verify(server, builds):
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        a, b = [transfer(server, installation, cam, root / version, version)
                for version, installation, cam in builds]
        if a["xml"] == b["xml"] or a["ref"] != b["ref"] or a["axis"] != b["axis"]:
            raise ValueError("Expected distinct drafts with the same reference points")
        copy_other_xml(a, b)
        copy_other_xml(b, a)
        before = snapshot(root)
        env = dict(MM19_HOME=str(root / "absent"), MM_CAM_EXE=str(root / "absent.exe"))
        if any(Path(p).exists() for p in env.values()):
            raise ValueError("Expected nonexistent paths")
        with patch.dict(os.environ, env), stdio_session(server, timeout=90) as send:
            verify_copies(send, a, b)
            verify_copies(send, b, a)
        if snapshot(root) != before:
            raise ValueError("Comparison changed the copies or their saved controls")
        print("Two independent writers, eight relocated folders, 12 file and 10 reference checks")
        print("Swapped inventories: distinct XML names, all eight images and BMP identical")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    for version in ("19", "20"):
        for key in ("installation", "cam"):
            parser.add_argument(key + version, type=Path)
    args = parser.parse_args()
    builds = [(editor, getattr(args, "installation" + v).resolve(strict=True),
               getattr(args, "cam" + v).resolve(strict=True))
              for v, editor in (("19", "19.0.0.5"), ("20", "20.0.1.7"))]
    verify(args.server.resolve(strict=True), builds)
