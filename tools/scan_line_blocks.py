"""Summarize OSD v2 line records without reading meshes through MachineCore."""
import argparse
from collections import Counter
import json
from math import isfinite
from pathlib import Path
import struct

from scan_osd import V2_SIZES


TITLE = b"OpenGL stream file (version 2.00)"


def analyze(data):
    """Count complete segments, including zero-length pairs, separately per block."""
    if len(data) < 105 or TITLE not in data[:100] or struct.unpack_from("<i", data, 101)[0] != 2:
        raise ValueError("Invalid v2 header")
    counts = Counter()
    mode = None
    pos = 105
    while pos < len(data):
        code = data[pos]
        pos += 1
        if code >= len(V2_SIZES) or pos + V2_SIZES[code] > len(data):
            raise ValueError("Incomplete or unknown record")
        if code == 0:
            if mode is not None:
                raise ValueError("Nested Begin")
            mode, = struct.unpack_from("<i", data, pos)
            if mode not in range(1, 7):
                raise ValueError("Unsupported primitive mode")
            size = 0
            first = previous = None
        elif code == 3:
            if mode is None:
                raise ValueError("Vertex outside block")
            if mode <= 3:
                point = struct.unpack_from("<3f", data, pos)
                if not all(map(isfinite, point)):
                    raise ValueError("Nonfinite line vertex")
                if size == 0:
                    first = point
                elif mode != 1 or size % 2:
                    counts["segments"] += 1
                    if previous == point:
                        counts["coincident"] += 1
                previous = point
            size += 1
        elif code == 1:
            if mode is None:
                raise ValueError("End outside block")
            if mode <= 3:
                counts["blocks"] += 1
                counts["lineVertices"] += size
                if size == 0:
                    counts["emptyBlocks"] += 1
                elif mode == 1 and size % 2:
                    counts["unpairedVertices"] += 1
                elif mode != 1 and size == 1:
                    counts["singlePointPaths"] += 1
                elif mode == 2:
                    counts["segments"] += 1
                    if previous == first:
                        counts["coincident"] += 1
            else:
                counts["surfaceVertices"] += size
            mode = None
        elif code == 9:
            counts["snapLineRecords"] += 1
        pos += V2_SIZES[code]
    if mode is not None:
        raise ValueError("Missing End")
    return counts


def summarize(root):
    files, totals, errors = Counter(), Counter(), Counter()
    for path in root.rglob("*.osd"):
        if not path.is_file():
            continue
        files["all"] += 1
        data = path.read_bytes()
        if TITLE not in data[:100]:
            files["otherHeader"] += 1
            continue
        try:
            counts = analyze(data)
        except ValueError as exc:
            errors[str(exc)] += 1
            continue
        totals.update(counts)
        files["parsed"] += 1
        files.update(key for key, value in counts.items() if value)
        if counts["blocks"] > 1:
            files["multipleBlocks"] += 1
        if counts["snapLineRecords"] and not counts["blocks"]:
            files["snapLinesWithoutLineBlocks"] += 1
        if not counts["surfaceVertices"]:
            files["withoutSurfaceVertices"] += 1
            if counts["blocks"]:
                files["lineBlocksWithoutSurfaceVertices"] += 1
            if counts["segments"] > counts["coincident"]:
                files["nonzeroSegmentsWithoutSurfaceVertices"] += 1
    return dict(files=dict(files), totals=dict(totals), rejected=dict(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    root = parser.parse_args().directory
    if not root.is_dir():
        parser.error("Expected an existing directory")
    print(json.dumps(summarize(root), indent=2, sort_keys=True))
