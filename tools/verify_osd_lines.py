"""Cross-check inspect_osd_lines with synthetic records and optionally a local OSD v2 library."""
import argparse
from collections import Counter
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from scan_line_blocks import TITLE, analyze
from scan_osd import V2_SIZES
from verify_layout import stdio_session
from verify_line_axes import line_sample
from verify_line_blocks import A, B, C, HEADER, SNAP, block, samples


FIELDS = ("blocks", "lineVertices", "surfaceVertices", "segments", "coincident",
          "emptyBlocks", "unpairedVertices", "singlePointPaths", "snapLineRecords")


def expected(data):
    counts = analyze(data)
    # Bound only Vertex records in line modes, including any incomplete pair.
    low, high = [float("inf")] * 3, [-float("inf")] * 3
    pos, line, metadata = 105, False, True
    while pos < len(data):
        code = data[pos]
        if code not in (5, 6, 7):
            metadata = False
        if code == 0:
            line = struct.unpack_from("<i", data, pos + 1)[0] in (1, 2, 3)
        elif code == 1:
            line = False
        elif code == 3 and line:
            for i, x in enumerate(struct.unpack_from("<3f", data, pos + 1)):
                if x < low[i]:
                    low[i] = x
                if x > high[i]:
                    high[i] = x
        pos += 1 + V2_SIZES[code]
    bounds = None
    if counts["lineVertices"]:
        bounds = dict(min=low, max=high, extent=[b-a for a, b in zip(low, high)])
    return dict(schema="mm.osd-lines/1", metadataOnly=metadata, frame="osd-local", units="unknown",
                bounds=bounds, **{key: counts[key] for key in FIELDS})


def fixtures():
    yield from samples().values()
    for mode in (1, 2, 3):
        for size in range(5):
            yield line_sample(mode, size)
    # Research #1 comment 7692836248. Add a nonidentity Matrix and a distant SnapPoint.
    matrix = struct.pack("<B16d", 7, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 17, -23, 12, 1)
    points = [A, (2, 0, 0), (2, 3, 0), (0, 3, 0)]
    for mode, size in ((1, 0), (1, 2), (1, 3), (2, 4)):
        yield HEADER + matrix + block(mode, *points[:size]) + struct.pack("<B6d", 8, 70, 80, 90, 0, 0, 1)
    yield HEADER + block(4, A, B, C) + block(2) + SNAP
    yield HEADER + block(4, A, B, C) + block(3, (20, 1.25, 7), (22, -1.5, 9.5)) + SNAP
    yield HEADER + block(1, (0.1, -0.02, 0.3), (0.1, -0.02, 0.3))
    yield HEADER + matrix


def verify(server, installation, library=False):
    tool = "inspect_osd_lines"
    with TemporaryDirectory() as temp, stdio_session(server, installation, timeout=300) as send:
        entry, = (item for item in send("tools/list", {})["tools"] if item["name"] == tool)
        if not entry["annotations"]["readOnlyHint"]:
            raise ValueError("Expected read-only line inspection")

        def check(path, data, reject=False):
            result = send("tools/call", dict(name=tool, arguments=dict(path=str(path))))
            text = result["content"][0]["text"]
            if reject:
                if not result.get("isError") or text.rsplit(": ", 1)[-1] != "OSD_INVALID":
                    raise ValueError("Expected OSD_INVALID")
            else:
                if result.get("isError"):
                    raise ValueError(text[:160])
                actual, target = json.loads(text), expected(data)
                if actual != target:
                    raise ValueError(f"Differing fields: {[k for k in target if actual.get(k) != target[k]]}")
                return actual

        path = Path(temp).resolve() / "lines.osd"
        invalid = [b"", HEADER, HEADER + SNAP, HEADER + block(1)[:-1], HEADER + block(1) + SNAP[:-1],
                   HEADER + b"\x01", HEADER + block(1)[:-1] + block(2), HEADER + block(4, A, B),
                   HEADER + block(3, (float("inf"), 0, 0)), HEADER + block(1, A, B)[5:] + block(2),
                   HEADER[:101] + struct.pack("<i", 1) + block(1), HEADER + block(1) + b"\xff"]
        for data in invalid:
            path.write_bytes(data)
            check(path, data, reject=True)
        for count, data in enumerate(fixtures(), 1):
            path.write_bytes(data)
            check(path, data)
            if path.read_bytes() != data:
                raise ValueError("Synthetic OSD changed")
        print(f"Line inspection passed: {len(invalid)} rejections, recovery and {count} reports")

        if library:
            files, totals = Counter(), Counter()
            for source in (installation.parent / "Machines/Schemas").rglob("*.osd"):
                if not source.is_file():
                    continue
                data = source.read_bytes()
                if TITLE not in data[:100]:
                    continue
                report = check(source, data)
                files["checked"] += 1
                files["metadata"] += int(report["metadataOnly"])
                files["emptyAndSurface"] += int(report["emptyBlocks"] > 0 and report["surfaceVertices"] > 0)
                totals.update({k: report[k] for k in FIELDS})
            if not files["checked"]:
                raise ValueError("Expected at least one local OSD v2")
            print(json.dumps(dict(files=files, totals=totals), sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("server", type=Path)
    parser.add_argument("installation", type=Path)
    parser.add_argument("--library", action="store_true", help="Compare local v2 files and print totals only")
    args = parser.parse_args()
    verify(args.server.resolve(strict=True), args.installation.resolve(strict=True), args.library)
