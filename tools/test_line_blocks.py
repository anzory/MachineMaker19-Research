"""Line block counts are independent of surface and snap records."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scan_line_blocks import analyze, summarize
from verify_line_blocks import A, B, C, HEADER, SNAP, block, samples


class LineBlocks(unittest.TestCase):
    def test_block_boundaries(self):
        cases = samples()
        keys = ("blocks", "lineVertices", "segments", "coincident", "emptyBlocks",
                "unpairedVertices", "singlePointPaths", "snapLineRecords")
        expected = {
            "empty": (1, 0, 0, 0, 1, 0, 0, 1),
            "pair": (1, 2, 1, 0, 0, 0, 0, 1),
            "split": (2, 2, 0, 0, 0, 2, 0, 1),
            "repeated": (1, 4, 2, 1, 0, 0, 0, 2),
            "loop": (1, 4, 4, 1, 0, 0, 0, 1),
            "strip": (1, 4, 3, 1, 0, 0, 0, 1),
            "single": (2, 2, 0, 0, 0, 0, 2, 1),
            "mixed": (3, 6, 3, 1, 1, 1, 0, 1),
        }
        self.assertEqual(cases.keys(), expected.keys())
        for name, result in expected.items():
            with self.subTest(name=name):
                counts = analyze(cases[name])
                self.assertEqual(tuple(counts[k] for k in keys), result)
                self.assertEqual(counts["surfaceVertices"], 0)

    def test_separate_snap_and_surface(self):
        self.assertEqual(analyze(HEADER + SNAP), {"snapLineRecords": 1})
        data = HEADER + block(4, A, B, C) + block(2, A, B) + SNAP
        self.assertEqual(analyze(data), dict(surfaceVertices=3, blocks=1, lineVertices=2,
                                             segments=2, snapLineRecords=1))

    def test_exact_coordinates(self):
        data = HEADER + block(1, A, (-0.0, 0, 0), A, (1e-10, 0, 0))
        self.assertEqual(analyze(data)["coincident"], 1)

    def test_no_partial_results(self):
        for bad in (b"", HEADER[:-1], HEADER + b"\x01", HEADER + SNAP[:-1], HEADER + b"\xff",
                    HEADER + block(1)[:-1], HEADER + block(1)[:-1] + block(2),
                    HEADER + block(1, A, B)[5:], HEADER + block(0), HEADER + block(1, A, (0, 0, float("nan")))):
            with self.subTest(data=bad[-10:]), self.assertRaises(ValueError):
                analyze(bad)

    def test_summary(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            cases = [HEADER + SNAP, samples()["split"], samples()["pair"], HEADER + block(1, A, A),
                     HEADER + block(1, A, A) + SNAP[:-1], b"other"]
            for i, data in enumerate(cases):
                (root / f"{i}.osd").write_bytes(data)
            report = summarize(root)
        self.assertEqual(report["files"], dict(all=6, parsed=4, otherHeader=1, withoutSurfaceVertices=4,
                                               nonzeroSegmentsWithoutSurfaceVertices=1, multipleBlocks=1,
                                               lineBlocksWithoutSurfaceVertices=3, snapLinesWithoutLineBlocks=1,
                                               snapLineRecords=3, blocks=3, lineVertices=3, unpairedVertices=1,
                                               segments=2, coincident=1))
        self.assertEqual(report["totals"]["blocks"], 4)
        self.assertEqual(report["rejected"], {"Incomplete or unknown record": 1})
