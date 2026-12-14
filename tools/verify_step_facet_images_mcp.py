"""Verify STEP facet images and their lifetime over MCP stdio."""

import argparse
from hashlib import sha256
import json
from math import sqrt
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from step_pair import step_assembly
from verify_step_facets_mcp import leaf_facets, synthetic_distinct, verify_errors
from verify_step_import_mcp import VERSIONS, stdio_session
from verify_step_placements_mcp import SCALES, pair, synthetic, twin
from verify_step_source_mcp import digest_file, unique_fields


CREATE = "create_step_facet_images"
IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


def rounded_vector(values):
    return tuple(value or 0.0 for value in struct.unpack("<3f", struct.pack("<3f", *values)))


def expected_osd(triangles):
    data = bytearray(struct.pack("<101pi", b"OpenGL stream file (version 2.00)", 2))
    data.extend(struct.pack("<B16d", 7, *IDENTITY))
    data.extend(struct.pack("<Bi", 0, 4))  # GL_TRIANGLES mode, independent of face count
    for triangle in triangles:
        a, b, c = map(rounded_vector, triangle["points"])
        ux, uy, uz = (end - start for end, start in zip(b, a))
        vx, vy, vz = (end - start for end, start in zip(c, a))
        normal = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
        length = sqrt(sum(value * value for value in normal))
        normal = rounded_vector([value / length for value in normal])
        data.extend(struct.pack("<B3f", 2, *normal))
        for vertex in (a, b, c):
            data.extend(struct.pack("<B3f", 3, *vertex))
    return bytes(data) + b"\x01"


def create(send, arguments, error=None, *, may_reject=False):
    reply = send("tools/call", dict(name=CREATE, arguments=arguments))
    content = reply.get("content", [])
    if len(content) != 1 or content[0].get("type") != "text":
        raise ValueError(f"{CREATE}: expected one MCP text result")
    payload = content[0]["text"]
    if any(marker in payload for marker in ("private-", "MM09", "Wedge", "Distinct", "pair.step")):
        raise ValueError(f"{CREATE}: response exposed STEP source text or its path")
    if error is not None:
        if reply.get("isError") is not True or payload.rsplit(": ", 1)[-1] != error:
            raise ValueError(f"{CREATE}: expected {error}, received {payload}")
        return None
    if reply.get("isError"):
        if may_reject:
            return None
        raise ValueError(f"{CREATE}: unexpected MCP error {payload}")
    return json.loads(payload, object_pairs_hook=unique_fields)


def check_images(report, scratch, digest, scale, parts):
    directory = Path(report["directory"])
    if (not directory.is_absolute() or scratch not in directory.parents
            or directory.resolve(strict=True) != directory or not directory.is_dir()):
        raise ValueError("Expected an absolute regular temporary output directory")

    images = []
    for index, part in enumerate(parts, 1):
        triangles = part["triangles"]
        expected = expected_osd(triangles)
        filename = f"part-{index:04d}.osd"
        image = directory / filename
        if (image.resolve(strict=True) != image or not image.is_file()
                or image.read_bytes() != expected):
            raise ValueError(f"Incorrect OSD bytes for occurrence {part['path']} in {filename}")
        images.append(dict(path=part["path"], definitionId=part["definitionId"], solidId=part["solidId"],
                           file=filename, sha256=sha256(expected).hexdigest(), size=len(expected),
                           triangleCount=len(triangles)))

    expected = dict(schema="mm.step-facet-images/1", sourceSha256=digest, units="mm", sourceToMm=scale,
                    frame="assembly-root", converterRun=False, topologyChecked=False, temporary=True,
                    directory=str(directory), triangleCount=sum(image["triangleCount"] for image in images),
                    images=images)
    if type(report["sourceToMm"]) not in (int, float) or report["sourceToMm"] != scale:
        raise ValueError("Unexpected STEP unit scale")
    # STEP unit conversion may be represented as a JSON integer or floating-point number.
    if json.dumps(dict(report, sourceToMm=scale), sort_keys=True) != json.dumps(expected, sort_keys=True):
        raise ValueError("Unexpected STEP facet image metadata")
    if set(directory.iterdir()) != {directory / image["file"] for image in images}:
        raise ValueError("Unexpected files beside the OSD images")
    return directory


def many_occurrences(count):
    rows = []
    parts = leaf_facets(pair(1))
    for index in range(count - len(parts)):
        usage = 1000 + index * 4
        rows.extend((
            f"#{usage}=NEXT_ASSEMBLY_USAGE_OCCURRENCE('','','',#12,#16,$);",
            f"#{usage+1}=PRODUCT_DEFINITION_SHAPE('','',#{usage});",
            f"#{usage+2}=(REPRESENTATION_RELATIONSHIP('','',#66,#30) "
            "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#70) SHAPE_REPRESENTATION_RELATIONSHIP());",
            f"#{usage+3}=CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#{usage+2},#{usage+1});",
        ))
        parts.append(dict(parts[0], path=[usage]))
    raw = step_assembly().replace(b"\nENDSEC;\nEND-ISO",
                                  ("\n" + "\n".join(rows) + "\nENDSEC;\nEND-ISO").encode("ascii"))
    return raw, parts


def verify_cleanup_paths(root, outputs):
    edited, moved_directory, replaced_directory, moved_file, replaced_file, link_directory, hardlink_dir = outputs
    keep = {}

    image = edited / "part-0001.osd"
    keep[image] = image.read_bytes() + b"user edit"
    image.write_bytes(keep[image])

    moved = root / "moved images"
    moved_directory.rename(moved)
    keep.update((path, path.read_bytes()) for path in moved.iterdir())

    backup = root / "original images"
    replaced_directory.rename(backup)
    replaced_directory.mkdir()
    for original in backup.iterdir():
        replacement = replaced_directory / original.name
        keep[original] = keep[replacement] = original.read_bytes()
        replacement.write_bytes(keep[replacement])

    image = moved_file / "part-0001.osd"
    destination = root / "moved image.osd"
    image.rename(destination)
    keep[destination] = destination.read_bytes()

    image = replaced_file / "part-0001.osd"
    original = root / "original image.osd"
    image.rename(original)
    keep[image] = keep[original] = original.read_bytes()
    image.write_bytes(keep[image])

    original = hardlink_dir / "part-0001.osd"
    sibling = root / "second name.osd"
    os.link(original, sibling)
    keep[original] = keep[sibling] = original.read_bytes()

    image = link_directory / "part-0001.osd"
    target = root / "link target.osd"
    image.rename(target)
    keep[target] = target.read_bytes()
    try:
        image.symlink_to(target)
    except OSError:
        # Windows may require Developer Mode or elevated privileges for symlinks.
        return keep, None
    return keep, (image, target)


def verify_version(server, version, root):
    workdir = root / "STEP inputs"
    scratch = root / "server temp"
    workdir.mkdir(parents=True)
    scratch.mkdir()
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    sources = {}
    outputs = []

    with stdio_session(server, installation, workdir, scratch) as send:
        tool, = [entry for entry in send("tools/list", {})["tools"] if entry["name"] == CREATE]
        if tool.get("annotations", {}).get("readOnlyHint") is not False:
            raise ValueError("STEP facet image creation must advertise writing files")
        schema = tool["inputSchema"]
        fields = {"path", "sourceSha256"}
        if (set(schema["required"]) != fields or set(schema["properties"]) != fields
                or any(schema["properties"][field]["type"] != "string" for field in fields)):
            raise ValueError(f"Unexpected {CREATE} schema: {schema}")

        def run_case(name, raw, scale=None, parts=None, *, supplied_digest=None, error=None, extra=None):
            source = workdir / f"private-file-marker {name}.step"
            source.write_bytes(raw)
            digest = sha256(raw).hexdigest()
            sources[source] = digest
            arguments = dict(path=str(source), sourceSha256=digest if supplied_digest is None else supplied_digest)
            arguments.update(extra or {})
            before = set(root.rglob("*"))
            report = create(send, arguments, error, may_reject=extra is not None)
            if digest_file(source) != digest:
                raise ValueError(f"{name}: STEP input changed during image creation")
            after = set(root.rglob("*"))
            if report is None:
                if after != before:
                    raise ValueError(f"{name}: failed request changed the filesystem")
                return
            directory = check_images(report, scratch, digest, scale, parts)
            new_paths = {directory, *directory.iterdir()}
            new_paths.update(parent for parent in directory.parents if scratch in parent.parents)
            if directory in before or after != before | new_paths:
                raise ValueError(f"{name}: output reused a directory or wrote unexpected paths")
            outputs.append(directory)

        for unit, scale in SCALES.items():
            run_case(f"Pair-{unit}", step_assembly(unit), scale, leaf_facets(pair(scale)))
            for order in ("CD", "DC"):
                run_case(f"Twin-{order}-{unit}", step_assembly(unit, nested=True, reverse_root=order == "DC"),
                         scale, leaf_facets(twin(scale, order)))
            raw, placements = synthetic(scale, unit)
            run_case(f"shifted origin-{unit}", raw, scale, leaf_facets(placements, offset=300))
            raw, parts = synthetic_distinct(scale, unit)
            run_case(f"distinct geometry-{unit}", raw, scale, parts)

        verify_errors(run_case)
        raw = step_assembly()
        # This is intentionally an open set. Reading three triangles does not
        # certify the CLOSED_SHELL declaration. The OpenGL mode remains four.
        open_set = raw.replace(b"(#42,#49,#56,#63)", b"(#42,#49,#56)")
        run_case("three faces", open_set, 1, [dict(p, triangles=p["triangles"][:3])
                                              for p in leaf_facets(pair(1))])
        translation = b"(10.0,20.0,30.0)"
        if raw.count(translation) != 1:
            raise ValueError("Expected one translation for the precision fixtures")
        # The X values straddle a float32 exponent boundary. Their rounding errors differ.
        original, second = leaf_facets(pair(1))
        shifted = [dict(triangle, points=[[x + 8180.0007, y, z] for x, y, z in triangle["points"]])
                   for triangle in original["triangles"]]
        run_case("rounded normals", raw.replace(translation, b"(8190.0007,20.0,30.0)"), 1,
                 [dict(original, triangles=shifted), second])
        run_case("precision", raw.replace(translation, b"(1000000.1,20.0,30.0)"), error="STEP_FACET_PRECISION")
        large, parts = many_occurrences(256)
        run_case("256 images", large, 1, parts)
        oversized, _ = many_occurrences(257)
        run_case("257 images", oversized, error="STEP_FACET_LIMIT")

        destination = root / "requested output"
        run_case("supplied output path", raw, 1, leaf_facets(pair(1)), extra={"outputPath": str(destination)})
        if destination.exists():
            raise ValueError("Request wrote to a caller-supplied output path")

        while len(outputs) < 64:
            run_case("repeated Pair", raw, 1, leaf_facets(pair(1)))
        run_case("65th successful request", raw, error="STEP_FACET_LIMIT")
        preserved, symlink = verify_cleanup_paths(root, outputs[:7])

    if any(directory.exists() for directory in outputs[7:]):
        raise ValueError("EOF left unchanged temporary image directories")
    if any((outputs[index] / "part-0002.osd").exists() for index in (0, 3, 4, 5, 6)):
        raise ValueError("EOF left an unchanged image beside a moved, replaced, or edited image")
    if any(not path.is_file() or path.read_bytes() != expected for path, expected in preserved.items()):
        raise ValueError("EOF removed or changed a moved, replaced, or edited image")
    if symlink is not None:
        link, target = symlink
        if not link.is_symlink() or link.resolve(strict=True) != target:
            raise ValueError("EOF removed or redirected the replacement symlink")
        link.unlink()
    if set(workdir.iterdir()) != set(sources) or any(digest_file(source) != digest
                                                    for source, digest in sources.items()):
        raise ValueError("STEP facet image creation changed the input directory")
    print(version, len(outputs), "STEP facet image requests verified with byte oracles and EOF cleanup",
          "symlink checked" if symlink else "symlink unavailable")


def main(server, version=None):
    examples = Path(__file__).resolve().parents[1] / "contracts" / "layout"
    for filename, generate in (("pair-shifted.step", synthetic), ("pair-distinct.step", synthetic_distinct)):
        if (examples / filename).read_bytes() != generate(1, "mm")[0]:
            raise ValueError(f"{filename}: fixture differs from the generated bytes")
    with TemporaryDirectory(prefix="mm-step-facet-images-") as temp:
        root = Path(temp).resolve()
        for selected in (version,) if version else VERSIONS:
            verify_version(server, selected, root / selected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", choices=VERSIONS, help="Check just one installation (default: both)")
    args = parser.parse_args()
    main(args.server.resolve(strict=True), args.version)
