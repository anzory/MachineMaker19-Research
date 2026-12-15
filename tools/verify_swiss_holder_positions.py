"""Measure synthetic Swiss holder coordinates through the standard MachineCore writer."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from swiss_facet_inputs import DEFAULT_BRANCHES, DIMENSIONS, PINS, prepare
from swiss_holder_reference import POSITIONS, expected_xml, holder_frames, xml_points
from verify_step_import_mcp import VERSIONS
from verify_swiss_facet_core import check_inputs, check_stages, preview_groups
from verify_swiss_facet_dimensions_core import check_images, check_pose
from verify_swiss_facet_draft_mcp import SAVED_PINS
from verify_swiss_holder_state import check_holder_stages, check_xml_holders
from verify_swiss_manual_b_mcp import check_matrix
from verify_swiss_pair_core import run_core

def verify(server, version, root):
    seen = set()
    for profile, index in ((0, 0), (0, 1), (1, 2), (2, 3)):
        center, thickness, angles, input_b, saved_b = DIMENSIONS[index]
        pins, saved = dict(PINS, AxisB=input_b), dict(SAVED_PINS, AxisB=saved_b)
        folder = root / str(index)
        folder.mkdir()
        inputs, occurrences, previews = prepare(
            server, version, folder, cases=(angles,), center=center, thickness=thickness,
            branches=DEFAULT_BRANCHES, pins=pins,
        )
        expected = preview_groups(occurrences, previews[angles], DEFAULT_BRANCHES)
        check_inputs(folder, inputs, pins=pins)
        run_core(version, folder, facet_dimensions=index, image_stages=True, holder_stages=True,
                 holder_profile=profile)
        check_inputs(folder, inputs, pins=pins)
        output = folder / "schemes"
        pose, = json.loads((output / "poses.json").read_text(encoding="utf-8-sig"))
        path = check_pose(pose, angles, center, thickness, output, seen)
        check_xml_holders(path)
        check_images(path, pose["AxisB"], inputs, expected, saved)
        check_stages(pose, pins, saved)
        requested = POSITIONS[profile]
        loaded = (requested[0], (89.99902, 0.1, -89.99902)) if profile == 2 else requested
        check_holder_stages(pose["HolderStages"], requested, loaded)
        if xml_points(path) != expected_xml(*loaded):
            raise ValueError(f"{path}: unexpected Tool1 coordinates")
        frames = holder_frames(version, *angles, center, thickness, *loaded)
        check_matrix(pose["Lathe7"], frames["lathe7"], "Lathe7 in X1")
        check_matrix(pose["Axial11"], frames["axial11"], "Axial11 in X1")
        print(version, angles, "XML", xml_points(path), "loaded", loaded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("--version", required=True, choices=VERSIONS)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mm-swiss-holder-positions-") as directory:
        verify(args.server.resolve(strict=True), args.version, Path(directory).resolve())
