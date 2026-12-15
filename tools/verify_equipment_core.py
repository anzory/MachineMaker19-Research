"""Verify the synthetic milling connector and explicit vs. registered equipment routes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from equipment_matrices import check_matrices
from verify_equipment_mcp import check_value, quarter_turn_y, translation


def sample(home, route, variant):
    script = Path(__file__).resolve().with_name("Probe-EquipmentCore.ps1")
    with TemporaryDirectory(prefix="mm10-") as sandbox:
        env = dict(os.environ, TEMP=sandbox, TMP=sandbox, TMPDIR=sandbox)
        result = subprocess.run(["pwsh", "-NoProfile", "-NoLogo", "-File", script, "-MachineMaker", home,
                                 "-Route", route, "-BaseMatrix", variant, "-Folder", sandbox],
                                cwd=sandbox, env=env, encoding="utf-8", capture_output=True, timeout=60)
        if result.returncode:
            raise RuntimeError(result.stderr)
        observed = json.loads(result.stdout)
    local = (-40, -410, -567)
    if route == "Selector" and variant != "Matching":
        local = (0, 0, 0) if variant == "Absent" else (17, -410, -567)
    x, y, z = local
    world = translation(x - 100, y + 100, z)
    fields = ("seat_world", "base_local", "base_world", "axis_local", "axis_world", "output_local", "output_world")
    points = check_matrices(*(observed[key] for key in fields))
    check_value(observed, dict(route=route, matrix_variant=variant, seat_id="ConnectorBlock1",
                               seat_is_selector=route == "Selector", equipment_state=True,
                               seat_world=translation(-100, 100, 0), base_local=translation(*local),
                               base_world=world, axis_local=quarter_turn_y(-1), output_local=quarter_turn_y(1),
                               output_world=world, table_world=translation(-580, -310, -777)), "readback")
    check_value(list(points["point"]["world"]), [x - 90, y + 130, z + 40], "world P")
    check_value(list(points["point"]["seat"]), [x + 10, y + 30, z + 40], "seat P")
    return points


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("machine_maker", type=Path, nargs="+")
    for folder in parser.parse_args().machine_maker:
        for route in ("Selector", "Registered"):
            for variant in ("Matching", "Absent", "Different"):
                measured = sample(folder.resolve(strict=True), route, variant)
                print(folder.parent.name, route, variant, measured["base_local_classification"],
                      tuple(round(x, 6) for x in measured["point"]["world"]))
