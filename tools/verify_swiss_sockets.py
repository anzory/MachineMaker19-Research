"""MM-08: validate MachineCore readback and predict the opposite socket in X1.

The predicted matrix is not a measurement from the CAM tool selector.
"""
import argparse
import json
import math
from pathlib import Path


CASES = {(0, 0, 10), (45, 0, 10), (45, 45, 10), (0, 0, 23.75)}


def verify(rows, reference):
    observed = {(row["Initial"], row["Design"], row["Thickness"]) for row in rows}
    if len(rows) != len(CASES) or observed != CASES:
        raise ValueError("Expected the four distinct MM-08 cases")
    poses = {(row["Initial"], row["Design"]): row for row in reference}
    for row in rows:
        i, d, thickness = row["Initial"], row["Design"], row["Thickness"]
        expected = poses[i, d]
        if (row["Parent"] != "X1" or row["Template"] != expected["Template"] or
                row["X1TurnNumbers"] != [7] or row["BTools1Numbers"] != [11] or
                row["BTools2Numbers"] != []):
            raise ValueError(f"Unexpected MachineCore layout at {i}/{d}, {thickness} mm")
        for key in ("AxisB", "Lathe7", "Axial11"):
            if len(row[key]) != 16 or not all(
                math.isclose(a, b, rel_tol=0, abs_tol=1e-8)
                for a, b in zip(row[key], expected[key], strict=True)
            ):
                raise ValueError(f"{key} differs from MM-05 at {i}/{d}, {thickness} mm")

        # Swiss Type A only. Counter socket axes are +Y, +X, -Z of the main
        # socket. Its origin lies one thickness along the main socket's +Z.
        main = row["Axial11"]
        counter = []
        for j in (0, 4, 8):
            x, y, z, p = main[j:j + 4]
            counter.extend((y, x, -z, p + thickness * z))
        counter.extend((0, 0, 0, 1))
        yield dict(initial=i, design=d, thickness=thickness, predictedCounterInX1=counter)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("readback", type=Path, help="Local JSON from -SwissSocketPairs")
    parser.add_argument("version", choices=("19", "20"))
    args = parser.parse_args()
    folder = Path(__file__).resolve().parents[1] / "contracts" / "swiss" / ("v" + args.version)
    rows = json.loads(args.readback.read_text(encoding="utf-8-sig"))
    reference = json.loads((folder / "poses.json").read_text(encoding="utf-8-sig"))
    print(json.dumps(list(verify(rows, reference)), allow_nan=False, indent=2))
