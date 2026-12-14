"""Count headers and check record boundaries under a SprutCAM machine library."""
import argparse
from collections import Counter
import json
from pathlib import Path


V2_SIZES = (4, 0, 12, 12, 12, 1, 64, 128, 48, 72, 104)


def scan(root):
    headers, outcomes, first_unknown = Counter(), Counter(), Counter()
    for path in root.rglob("*.osd"):
        data = path.read_bytes()
        if b"OpenGL stream file (version 2.00)" not in data[:100]:
            headers["other"] += 1
            continue
        headers["v2"] += 1
        offset = 105
        if len(data) < offset:
            outcomes["short_header"] += 1
            continue
        while offset < len(data):
            op = data[offset]
            if op >= len(V2_SIZES):
                first_unknown[str(op)] += 1
                outcomes["unknown_opcode"] += 1
                break
            offset += 1 + V2_SIZES[op]
        else:
            outcomes["exact_eof" if offset == len(data) else "short_payload"] += 1
    return {"headers": dict(headers), "framing": dict(outcomes),
            "first_unknown_opcode": dict(first_unknown)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    root = parser.parse_args().directory
    if not root.is_dir():
        parser.error("Expected an existing directory")
    print(json.dumps(scan(root), indent=2, sort_keys=True))
