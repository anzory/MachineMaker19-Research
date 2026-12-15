"""Generate an OSD fixture with point, line, and arc snap records."""

import argparse
import hashlib
from pathlib import Path
import struct

if __package__:
    from .osd_exchange_fixture import fixture as exchange_fixture
else:
    from osd_exchange_fixture import fixture as exchange_fixture


def fixture() -> bytes:
    base = exchange_fixture()
    return b"".join((
        base[:-49],
        struct.pack("<B6d", 8, 1, 2, 3, 1, 0, 0),
        struct.pack("<B9d", 9, 1, 2, 3, 1, 2, 14, 0, 1, 0),
        struct.pack("<B13d", 10, 1, 2, 3, 0, 0, 1, 5, 6, 2, 3, 1, 7, 3),
    ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path)
    args = parser.parse_args()
    data = fixture()
    if args.output is not None:
        with args.output.open("xb") as target:
            target.write(data)
    print(len(data), hashlib.sha256(data).hexdigest())
