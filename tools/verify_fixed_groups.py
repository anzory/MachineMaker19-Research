"""Exercise repeated X, Y and Z simultaneously on one small synthetic OSD."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_base_points import SLIDE, tetrahedron
from verify_fixed_plan import plan_images, write_case
from verify_layout import EXAMPLE, load, stdio_session


MIB = 1024 * 1024
MATRIX_BYTES = 129
SOURCE = "images/slide.osd"


def estimate(rows, sizes):
    """Proposed research limits only. Count each output even if its source was already read."""
    if len(rows) > 64:
        raise ValueError("IMAGE_COUNT")
    total = 0
    for row in rows:
        size, has_matrix = sizes[row["model"]]
        final = size if has_matrix else size + MATRIX_BYTES
        if final > 32 * MIB:
            raise ValueError("OSD_DRAFT_TOO_LARGE")
        total += final
    if total > 128 * MIB:
        raise ValueError("IMAGE_BYTES")
    return total


def inputs(count, model):
    # All CAD branches and leaves deliberately share one display name.
    nodes = [dict(id="", parent=None, name="Mill", model=None)]
    bindings, placements = [], []
    for group in range(3):
        parent = f"/Items/{group}"
        nodes.append(dict(id=parent, parent="", name="Carriage", model=None))
        for index in range(group, count, 3):
            node = f"{parent}/Items/{index // 3}"
            nodes.append(dict(id=node, parent=parent, name="Carriage", model=SOURCE))
            bindings.append(dict(nodeId=node, target="XYZ"[(index // 3 + group) % 3]))
            matrix = [1, 0, 0, index + 0.125, 0, 1, 0, -index - 0.25, 0, 0, 1, index + 0.75, 0, 0, 0, 1]
            placements.append(dict(nodeId=node, matrixRowMajor=matrix))
    doc = dict(schema="mm.assembly/1", units="mm", nodes=nodes, diagnostics=[],
               models=[dict(path=SOURCE, sha256=sha256(model).hexdigest(), ch="not_requested")])
    layout = dict(nodes=load(EXAMPLE / "layout.json")["nodes"], bindings=bindings[::-1])
    return doc, layout, dict(units="mm", placements=placements[1:] + placements[:1])


def verify(server, installation, cam_exe):
    data = tetrahedron(SLIDE)
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=180) as send:
        root = Path(temp).resolve()
        manifest = root / "case.mm.json"
        (root / "images").mkdir()
        (root / SOURCE).write_bytes(data)

        def call(name):
            result = send("tools/call", dict(name=name, arguments=request))
            text = result["content"][0]["text"]
            if result.get("isError"):
                raise ValueError(text[:160])
            return json.loads(text)

        for count in (9, 64):
            doc, layout, poses = inputs(count, data)
            raw = json.dumps(doc).encode()
            manifest.write_bytes(raw)
            request = dict(path=str(manifest), layout=layout, poses=poses)
            preview = call("preview_machine_placements")
            report = call("check_milling_export")
            ids = [node["id"] for node in doc["nodes"] if node["model"]]
            targets = {b["nodeId"]: b["target"] for b in layout["bindings"]}
            matrices = {p["nodeId"]: p["matrixRowMajor"] for p in poses["placements"]}
            for result in (preview, report):
                for node, row in zip(ids, result["assignments"], strict=True):
                    if (row["nodeId"] != node or row["model"] != SOURCE or row["target"] != targets[node]
                            or row["matrixRowMajor"] != matrices[node]):
                        raise ValueError("Assignment or pose changed")
            size = estimate(report["assignments"], {SOURCE: (len(data), True)})
            for direct in (False, True):
                # The first three entries occupy X, Y, Z in the first CAD branch.
                fixed = ids[3:] if direct else ids
                rows = plan_images(preview, fixed[::-1])
                expected = []
                for node in ids:
                    name = targets[node]
                    if node in fixed:
                        name += "Part" + sha256(node.encode()).digest()[:8].hex().upper()
                    expected.append(name)
                if [row["image"] for row in rows] != [f"Images/{name}.osd" for name in expected]:
                    raise ValueError("Unexpected route order")
                images, error = write_case(server, installation, cam_exe, report, rows,
                                           {SOURCE: data}, {SOURCE: SLIDE})
                if (set(images) != set(expected) or len(set(images.values())) != count
                        or sum(map(len, images.values())) != size):
                    raise ValueError("Images lost, repeated or resized")
                if direct:
                    for old, new in zip(previous, expected, strict=True):
                        if baseline[old] != images[new]:
                            raise ValueError("Direct placement affected image bytes")
                else:
                    baseline, previous = images, expected
                print(f"{count} images, {len(fixed)} fixed, {size} bytes, two drafts, max error {error:.3g}")
            if manifest.read_bytes() != raw or (root / SOURCE).read_bytes() != data:
                raise ValueError("Input changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("server", "installation", "cam_exe"):
        parser.add_argument(arg, type=Path)
    args = parser.parse_args()
    verify(*(p.resolve(strict=True) for p in (args.server, args.installation, args.cam_exe)))
