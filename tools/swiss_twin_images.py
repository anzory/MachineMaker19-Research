"""Prepare four synthetic Swiss Twin OSD images and their original vertices."""

import os
from pathlib import Path

from step_confirmation import digest
from step_pair import step_assembly
from verify_fixed_transfer import snapshot
from verify_milling_worker import split_pose
from verify_step_confirmation_mcp import confirm
from verify_step_geometry_mcp import expected_geometry, inspect
from verify_step_import_mcp import VERSIONS, import_step, read_package, stdio_session
from verify_step_nested import identify
from verify_step_units import SCALES
from verify_swiss_local_reference import reference
from verify_swiss_manual_b_mcp import setup
from verify_swiss_step_images_mcp import check_images
from verify_swiss_step_mcp import ASSEMBLY_TO_X1


def prepare_twin(server: Path, version: str, root: Path, order: str):
    """Write four images under inputs in an empty private root and return metadata by stem."""
    if version not in VERSIONS:
        raise ValueError(f"Unsupported fixture version: {version!r}")
    if order not in ("CD", "DC"):
        raise ValueError(f"Unsupported Twin occurrence order: {order!r}")
    if not root.is_dir() or root.resolve(strict=True) != root.absolute() or any(root.iterdir()):
        raise ValueError(f"Expected an empty private temporary directory: {root}")
    root = root.resolve(strict=True)
    server = server.resolve(strict=True)
    installation = Path(os.environ["ProgramData"]) / f"Sprut Technology/SprutCAM/Version {version}/MachineMaker"
    _, rotating = reference(version)

    work, scratch, inputs = (root / name for name in ("STEP inputs", "server temp", "inputs"))
    for folder in (work, scratch, inputs):
        folder.mkdir()
    source = step_assembly("mm", nested=True, reverse_root=order == "DC")
    source_path = work / f"Twin-{order}-mm.step"
    with source_path.open("xb") as file:
        file.write(source)

    result = {}
    with stdio_session(server, installation, work, scratch) as send:
        receipt = import_step(send, source_path, digest(source))
        original, manifest, models = read_package(receipt, scratch, source, version, order)
        scale = SCALES["mm"]
        geometry = expected_geometry(receipt, manifest, models, version, order, scale)
        inspect(send, dict(path=str(original), manifestSha256=receipt["manifestSha256"]), geometry)
        confirmed, pin = confirm(send, receipt, snapshot(original.parent), scratch, {original.parent})

        leaves = [node for node in manifest["nodes"] if node["model"] is not None]
        bindings = []
        for leaf in leaves:
            label, _, _ = identify(models[leaf["model"]], scale)
            # Each subassembly contributes its A occurrence to X1 and its B occurrence to B.
            branch = "fixed" if label[1] == "A" else "rotating"
            bindings.append(dict(nodeId=leaf["id"], branch=branch))
        request = dict(path=str(confirmed), manifestSha256=pin, setup=setup(45.25, 12.5),
                       assemblyToX1=dict(frame="X1", units="mm", matrixRowMajor=ASSEMBLY_TO_X1),
                       bindings=bindings)
        _, images = check_images(send, root, scratch, request, receipt, leaves, models, rotating)

        counts = {"fixed": 0, "rotating": 0}
        prefixes = {"fixed": "X1", "rotating": "B"}
        for binding, occurrence in zip(bindings, geometry["occurrences"], strict=True):
            branch = binding["branch"]
            counts[branch] += 1
            stem = f"{prefixes[branch]}_{counts[branch]}"
            model = occurrence["model"]
            raw = images[model]
            _, matrix, _ = split_pose(raw)
            with (inputs / f"{stem}.osd").open("xb") as file:
                file.write(raw)
            # The inspector has compared these original vertices against its MCP response.
            result[stem] = dict(binding, localMatrixRowMajor=matrix, points=occurrence["points"],
                                model=model, sha256=digest(raw))
        if counts != {"fixed": 2, "rotating": 2}:
            raise ValueError(f"Expected two images per branch, got {counts}")

    if any(scratch.iterdir()):
        raise ValueError("Temporary MCP artifacts survived EOF")
    for stem, metadata in result.items():
        path = inputs / f"{stem}.osd"
        if digest(path.read_bytes()) != metadata["sha256"]:
            raise ValueError(f"Copied OSD image failed its digest check: {path}")
    return result
