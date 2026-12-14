"""Compare synthetic line blocks and line snaps with a local MachineCore installation."""
import argparse
import csv
import io
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory

from scan_line_blocks import TITLE, analyze


HEADER = struct.pack("<101pi", TITLE, 2)
A, B, C = (0, 0, 0), (1, 0, 0), (1, 2, 0)
SNAP = struct.pack("<B9d", 9, *A, *B, 0, 0, 1)


def block(mode, *points):
    return struct.pack("<Bi", 0, mode) + b"".join(struct.pack("<B3f", 3, *p) for p in points) + b"\x01"


def samples():
    return {
        "empty": HEADER + block(1) + SNAP,
        "pair": HEADER + block(1, A, B) + SNAP,
        "split": HEADER + block(1, A) + block(1, B) + SNAP,
        "repeated": HEADER + block(1, A, A, B, C) + SNAP * 2,
        "loop": HEADER + block(2, A, B, C, A) + SNAP,
        "strip": HEADER + block(3, A, A, B, C) + SNAP,
        "single": HEADER + block(2, A) + block(3, B) + SNAP,
        "mixed": HEADER + block(1, A, B, C) + block(2) + block(3, A, B, B) + SNAP,
    }


def verify(installation):
    from audit_osd import decode

    probe = Path(__file__).with_name("Probe-OSDLibrary.ps1")
    cases = samples()
    with TemporaryDirectory() as temp:
        for name, data in cases.items():
            Path(temp, name + ".osd").write_bytes(data)
        command = "& $args[0] -MachineMaker $args[1] -Library $args[2] | ConvertTo-Csv"
        result = subprocess.run(["pwsh", "-NoProfile", "-CommandWithArgs", command,
                                 str(probe), str(installation), temp],
                                check=True, stdout=subprocess.PIPE, timeout=90)
        rows = list(csv.DictReader(io.StringIO(result.stdout.decode("utf-8-sig"))))
        if sorted(row["File"] for row in rows) != sorted(name + ".osd" for name in cases):
            raise ValueError("Unexpected MachineCore sample set")
        for row in rows:
            name = Path(row["File"]).stem
            data = cases[name]
            measured, _, _ = decode(data)
            counts = analyze(data)
            if (int(row["Lines"]) != counts["blocks"] or int(row["Vertices"]) != 0
                    or int(row["Snaps"]) != 1 or measured["RawSnaps"] != counts["snapLineRecords"]):
                raise ValueError(f"{name}: line or snap count mismatch")
            for key, value in measured.items():
                if key != "RawSnaps" and str(value) != row[key]:
                    raise ValueError(f"{name}: mismatch in {key}")
    print(f"MachineCore matched {len(cases)} synthetic files including line and snap hashes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installation", type=Path)
    verify(parser.parse_args().installation.resolve(strict=True))
