"""Generate CHMaker pmLow hulls on copies of the ten OSDs from a synthetic Swiss Type A receipt."""

import argparse
import json
import math
import re
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from unittest.mock import patch
from xml.etree import ElementTree as ET

from audit_ch import FORMATS as CH_FORMATS, decode
from probe_native import generate_ch
from scan_osd import V2_SIZES
from verify_swiss_osd_assembly import TEMPLATE, digest, read_artifact, require


OSD_REFERENCES = {"Schema": "Images/Base.osd"}
OSD_REFERENCES.update({f"Axis{axis}": f"Images/Axis{axis}.osd"
                       for axis in ("X1", "B", "X2", "Y1", "Y2", "Z1", "Z2", "C1", "C2")})
IDENTITY = tuple(float(index % 5 == 0) for index in range(16))
CH_LAYOUTS = tuple(struct.Struct("<" + fmt) for fmt in CH_FORMATS)


def checked_inputs(receipt, assembly):
    profile = ("mm.swiss-osd-assembly/1", TEMPLATE, "mm", True)
    require(tuple(assembly[key] for key in ("schema", "template", "units", "temporary")) == profile,
            "Expected a temporary Swiss Type A assembly receipt in millimetres")
    require(re.fullmatch(r"MM_[a-f0-9]{32}", assembly["id"]), "Unexpected machine ID")
    source = Path(assembly["directory"])
    require(source.resolve(strict=True) == source and source.is_relative_to(receipt.parent),
            "Source assembly must be under the receipt directory")
    xml = source / f'{assembly["id"]}.xml'
    require(Path(assembly["xmlPath"]) == xml, "Unexpected XML path")
    names = {xml.name, *OSD_REFERENCES.values()}
    require(assembly["inventory"]["schema"] == "mm.swiss-files/1", "Unexpected inventory schema")
    entries = assembly["inventory"]["files"]
    inventory = {row["path"]: row for row in entries}
    require(len(entries) == len(names) and set(inventory) == names, "Unexpected source inventory")
    paths = {source / name for name in names}
    require(set(source.iterdir()) == {xml, source / "Images"} and
            (source / "Images").resolve(strict=True) == source / "Images" and
            set((source / "Images").iterdir()) == paths - {xml}, "Unexpected files in the source")
    snapshots = {}
    for name in sorted(names):
        path = source / name
        data = read_artifact(path)
        row = inventory[name]
        require(len(data) == row["size"] and digest(data) == row["sha256"],
                f"Changed source file {name}")
        snapshots[path] = data
    data = snapshots[xml]
    require(digest(data) == assembly["skeleton"]["xmlSha256"] and b"<!" not in data,
            "Unexpected XML bytes")
    require(assembly["manifestSha256"] == "ce821b43ce21520680463baff09890a0e4b134e2527adaad702fa48ce6f80237",
            "Expected the controlled split head")
    image_list = "".join(f"{name} {inventory[name]['sha256']}\n" for name in sorted(OSD_REFERENCES.values()))
    require(digest(image_list.encode()) == "b06fbd3aea5e5537d6db6b5e9769d68161d28abf6da9ece011346158fd3be326",
            "Expected the ten pinned OSD files")
    require(re.fullmatch(r"\{[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}\}", assembly["guid"]),
            "Unexpected GUID")
    # Compare only the profile. The original XML is checked by MachineCore before saving a new file.
    profile = data.decode("utf-8-sig").replace(assembly["id"], "ID").replace(assembly["guid"], "GUID")
    profile = re.sub('(?<=ID="MechanismGuid" Type="String" DefaultValue=")[0-9a-f-]{36}(?=")', 'MECH', profile)
    profile = re.sub('(?<=ID="SchemeContentHash" Type="String" Enabled="False" DefaultValue=")[0-9a-f]{64}(?=")',
                     'HASH', profile)
    require(digest(profile.encode()) == "c14173bed10ccb4a1d3889f09b0974f7bfbec4cc39602876a6e1dfbc985afc0e",
            "Expected the 19.11.0 split machine with six custom travels")
    machine, = ET.fromstring(data).findall("./SCType[@Type='SwissLathe2ChannelTemplate']")
    require(machine.get("Enabled") == "True", "Expected an enabled Swiss template")
    links = {}
    for parent in machine.iter():
        for image in parent.findall("ImageFile"):
            require(parent.tag not in links and "CHFileName" not in image.attrib,
                    f"Ambiguous or already assigned image on {parent.tag}")
            links[parent.tag] = image.attrib["DefaultValue"].replace("\\", "/")
    require(links == OSD_REFERENCES, "Unexpected OSD-to-node bindings")
    return xml, snapshots


def osd_matrix(osd):
    require(len(osd) > 105 and struct.unpack_from("<i", osd, 101) == (2,),
            "Expected OSD version 2")
    offset = 105
    matrices = []
    while offset < len(osd):
        opcode = osd[offset]
        require(opcode < len(V2_SIZES), "Unknown OSD record")
        end = offset + 1 + V2_SIZES[opcode]
        require(end <= len(osd), "Truncated OSD record")
        if opcode == 7:
            matrices.append(struct.unpack_from("<16d", osd, offset + 1))
        offset = end
    require(len(matrices) <= 1, "Multiple OSD matrices")
    return matrices[0] if matrices else IDENTITY


def check_hull_records(osd, ch):
    expected_matrix = osd_matrix(osd)
    require(len(ch) > 105 and ch[0] < 101, "Invalid CH header size")
    pending = False
    in_hull = False
    offset = 105
    while offset < len(ch):
        code = ch[offset]
        require(code < len(CH_LAYOUTS), "Unknown CH record")
        layout = CH_LAYOUTS[code]
        end = offset + 1 + layout.size
        require(end <= len(ch), "Truncated CH record")
        values = layout.unpack_from(ch, offset + 1)
        offset = end
        # The last 16 bytes of CH Box are opaque to the v1 reader.
        require(all(math.isfinite(value) for value in (values[:6] if code == 4 else values)),
                "Non-finite CH record")
        if code == 1:
            require(not in_hull and not pending and values == expected_matrix,
                    "CH matrix does not match the OSD or is out of order")
            pending = True
        elif code == 0:
            require(pending and not in_hull, "CH hull has no matching OSD matrix")
            pending = False
            in_hull = True
        elif code == 2:
            in_hull = False
        elif code == 5:
            require(len(set(values)) == 3, "Repeated vertex index within a CH triangle")
    require(not pending, "Unused CH matrix")
    stats = decode(ch)
    require((stats["Version"], stats["Mode"]) == (1, 1), "Expected CH v1 with pmLow preset")
    return stats


def prepare(receipt, installation, output):
    receipt_raw = read_artifact(receipt)
    source_xml, snapshots = checked_inputs(receipt, json.loads(receipt_raw))
    require(not output.is_relative_to(source_xml.parent) and
            not output.is_relative_to(installation.parent),
            "Output must be outside the source and installation directories")
    ch_maker = installation / "CHMaker" / "CHMaker.dll"
    ch_maker_hash = digest(read_artifact(ch_maker))
    require(ch_maker_hash == "24ae439b4bdc290c3fc64792f50ac69ff8883e980fa255fb568412dde187bb55",
            "Unexpected CHMaker build")

    output.mkdir()
    images = output / "Images"
    images.mkdir()
    rows = []
    written = {}
    with TemporaryDirectory(prefix="ch-temp-", dir=output) as temp, TemporaryDirectory(
            prefix="ch-tmp-", dir=output) as tmp:
        with patch.dict("os.environ", TEMP=temp, TMP=tmp, TMPDIR=temp):
            for node_id, reference in OSD_REFERENCES.items():
                source_osd = source_xml.parent / reference
                osd = output / reference
                osd_data = snapshots[source_osd]
                job = Path(temp) / node_id
                job.mkdir()
                job_osd = job / osd.name
                with job_osd.open("xb") as file:
                    file.write(osd_data)
                result = generate_ch(installation, job_osd)
                require(result.parent == job and result.suffix.lower() == ".ch",
                        f"{node_id}: unexpected CH output path {result}")
                ch_data = read_artifact(result)
                require(read_artifact(job_osd) == osd_data, f"{node_id}: altered OSD input")
                stats = check_hull_records(osd_data, ch_data)
                ch = osd.with_suffix(".ch")
                with osd.open("xb") as file:
                    file.write(osd_data)
                with ch.open("xb") as file:
                    file.write(ch_data)
                written.update({osd: osd_data, ch: ch_data})
                rows.append(dict(parentId=node_id, sourceOsdPath=str(source_osd),
                                 osdPath=str(osd), osdReference=str(Path(reference)),
                                 osdSha256=digest(osd_data), chPath=str(ch),
                                 chReference=str(ch.relative_to(output)), chSha256=digest(ch_data),
                                 chStats=stats))
    require(set(output.iterdir()) == {images} and set(images.iterdir()) == set(written),
            "Unexpected CH output files")
    for path, data in (*snapshots.items(), *written.items(), (receipt, receipt_raw)):
        require(read_artifact(path) == data, f"Changed file {path}")
    return dict(sourceXmlPath=str(source_xml), sourceXmlSha256=digest(snapshots[source_xml]),
                sourceReceiptPath=str(receipt), sourceReceiptSha256=digest(receipt_raw),
                installationChMakerSha256=ch_maker_hash, outputPath=str(output), rows=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path, help="Receipt for the generated ten-image assembly")
    parser.add_argument("installation", type=Path, help="MachineMaker installation directory")
    parser.add_argument("output", type=Path, help="New directory for Images/*.osd and Images/*.ch")
    args = parser.parse_args()
    print(json.dumps(prepare(args.receipt.resolve(strict=True),
                             args.installation.resolve(strict=True),
                             args.output.parent.resolve(strict=True) / args.output.name), indent=2))
