"""Probe fixed visual children with new synthetic files in isolated MachineCore processes."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
import subprocess
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from verify_base_points import BASE, EXAMPLE, HEAD, SLIDE, compare_points, load, static_chains, tetrahedron
from verify_milling_worker import check_image, check_template, split_pose


def check_xml(machine, children, direct):
    """Check added nodes in order, then check the remaining tree on an in-memory copy."""
    for axis in ("X", "Y", "Z"):
        parent, = machine.findall(f"Schema//SCType[@ID='Axis{axis}'][@Type='TMachineAxis']")
        fixed = parent.findall("SCType[@Type='TMachineAxis']")
        if axis == "Y":
            if not fixed or fixed[0].get("ID") != "AxisX":
                raise ValueError("Expected AxisX first under AxisY")
            fixed = fixed[1:]
        if [child.get("ID") for child in fixed] != [name for name in children if name.startswith(axis)]:
            raise ValueError(f"Unexpected child ID or order under {axis}")
        for child in fixed:
            name = child.attrib["ID"]
            image, = child.findall("ImageFile")
            if (child.get("Caption") != name
                    or image.attrib["DefaultValue"].replace("\\", "/") != f"Images/{name}.osd"
                    or any(child.find(key) is not None for key in
                           ("ParameterName", "AxisType", "Matrix", "Direction", "SCType"))):
                raise ValueError(f"Unexpected fixed child under {axis}")
            parent.remove(child)
    check_template(machine, direct)
    return static_chains(machine)


def check_draft(root, report, children, direct, sources, matrices, points):
    folder = (root / report["id"]).resolve(strict=True)
    if folder.parent != root or not folder.name.startswith("MM09_"):
        raise ValueError("Unexpected destination")
    xml, = folder.glob("*.xml")
    machine, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    if (report["nodes"] != 5 + len(children) or report["axesCount"] != 4 + len(children)
            or folder.name != xml.stem or xml.stem != report["id"]
            or machine.get("ID") != xml.stem or machine.find("GUID").get("DefaultValue") != report["guid"]):
        raise ValueError("Unexpected identity or node count")
    chains = check_xml(machine, children, direct)
    targets = direct | set(children)
    if {p.name for p in (folder / "Images").iterdir()} != {f"{t}.osd" for t in targets}:
        raise ValueError("Image set mismatch")
    error, images = 0, {}
    for key in sorted(targets):
        saved = (folder / f"Images/{key}.osd").read_bytes()
        source = key if key in sources else "Shared"
        if not check_image(saved, split_pose(sources[source])[0], matrices[key]):
            raise ValueError("Missing OSD matrix")
        if points[source] is not None:
            delta, _ = compare_points(saved, chains[key[0]], key[0], points[source], matrices[key])
            error = max(error, delta)
        images[key] = saved
    return xml, images, error


def check_sibling_rejections(xml, children, direct):
    """Distinguish a changed order from a changed node identity or a wrong reference."""
    original, = ET.parse(xml).getroot().findall("SCType[@Type='AbstractMachine']")
    for fault in ("order", "id", "caption", "parent", "link", "parameter", "holder"):
        machine = deepcopy(original)
        x = machine.find("Schema//SCType[@ID='AxisX']")
        first, second = x.findall("SCType[@Type='TMachineAxis']")
        if fault == "order":
            x.remove(second)
            x.insert(0, second)
        elif fault == "id":
            second.set("ID", first.get("ID"))
        elif fault == "caption":
            first.set("Caption", second.get("Caption"))
        elif fault == "parent":
            x.remove(first)
            machine.find("Schema/SCType[@ID='AxisZ']").append(first)
        elif fault == "link":
            second.find("ImageFile").set("DefaultValue", first.find("ImageFile").get("DefaultValue"))
        elif fault == "parameter":
            ET.SubElement(first, "ParameterName", DefaultValue="AxisXPos")
        else:
            holder = x.find("SCType[@ID='WorkpieceWorkpieceWrapper']")
            x.remove(holder)
            second.append(holder)
        try:
            check_xml(machine, children, direct)
        except ValueError:
            continue
        raise ValueError(f"Undetected sibling change: {fault}")


def verify(server, installation, cam_exe, keep=None, siblings=False):
    if keep is not None and keep.exists():
        raise ValueError("A new destination is required")
    poses = {r["nodeId"]: r["matrixRowMajor"] for r in load(EXAMPLE / "poses.json")["placements"]}
    points = {"X": SLIDE, "Z": HEAD}
    matrices = {"X": poses["/Items/0/Items/0"], "Z": poses["/Items/2"]}
    if siblings:
        points["Shared"] = HEAD
        for suffix in "AB12":
            matrices["XPart" + suffix] = poses["/Items/1"] if suffix in "A1" else BASE
        cases = [(order, with_x) for order in ("AB", "BA", "12", "21") for with_x in (False, True)]
    else:
        points.update(XAux=HEAD, ZAux=SLIDE)
        matrices.update(XAux=poses["/Items/1"], ZAux=BASE)
        cases = [(axes, True) for axes in ("", "X", "Z", "XZ")]
    sources = {key: tetrahedron(vertices) for key, vertices in points.items()}
    plan = {}
    for key, matrix in matrices.items():
        data = sources["Shared" if key.startswith("XPart") else key]
        plan[key] = dict(matrix=matrix, sha256=sha256(data).hexdigest())
    probe = Path(__file__).with_name("Probe-FixedImages.ps1")
    with TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        for key, data in sources.items():
            (root / f"{key}.osd").write_bytes(data)
        (root / "cases.json").write_text(json.dumps(plan), encoding="utf-8")
        reference = {}
        for variant, with_x in cases:
            direct = {"X", "Z"} if with_x else {"Z"}
            if siblings:
                children = ["XPart" + s for s in variant]
                options = ["-SiblingOrder", variant] + ([] if with_x else ["-WithoutX"])
            else:
                children = [axis + "Aux" for axis in variant]
                options = ["-Variant", variant or "none"]
            result = subprocess.run(["pwsh", "-NoProfile", "-File", str(probe), "-MachineMaker", str(installation),
                                     "-CamExe", str(cam_exe), "-Server", str(server), "-CaseRoot", str(root),
                                     *options], stdout=subprocess.PIPE, check=True, timeout=90)
            output = json.loads(result.stdout.decode("utf-8-sig"))
            reports = output if siblings else [output]
            if siblings and (len(reports) != 2 or reports[0]["id"] == reports[1]["id"]
                             or reports[0]["guid"] == reports[1]["guid"]):
                raise ValueError("Expected two independent drafts")
            for report in reports:
                xml, images, error = check_draft(root, report, children, direct, sources, matrices, points)
                if siblings:
                    check_sibling_rejections(xml, children, direct)
                for key, data in images.items():
                    label = key.replace("XPart1", "XPartA").replace("XPart2", "XPartB")
                    if reference.setdefault(label, data) != data:
                        raise ValueError(f"OSD bytes changed for {key}")
                print(f"{variant or 'control'} nodes={report['nodes']} AxesCount={report['axesCount']} "
                      f"images={len(images)} addresses=3 maxError={error:.3g}")
            if any((root / f"{k}.osd").read_bytes() != data for k, data in sources.items()):
                raise ValueError("Source modified")
        if keep is not None:
            copytree(xml.parent, keep)
            print("Local copy:", keep / xml.name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("--siblings", action="store_true", help="Save and reload two fixed siblings twice")
    parser.add_argument("--keep", type=Path, help="Keep the final checked copy in a new directory")
    args = parser.parse_args()
    verify(*(path.resolve(strict=True) for path in (args.server, args.installation, args.cam_exe)),
           keep=args.keep, siblings=args.siblings)
