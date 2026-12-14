"""Numerical checks for the proposed fixed image limits. No large files are allocated."""
import unittest

from verify_fixed_groups import MIB, estimate


class FixedBudgetTests(unittest.TestCase):
    def test_shared_source_counted_for_each_assignment(self):
        copies = [{"model": "same"}] * 64
        sizes = {"same": (2 * MIB - 129, False)}
        self.assertEqual(estimate(copies, sizes), 128 * MIB)
        with self.assertRaisesRegex(ValueError, "IMAGE_BYTES"):
            estimate(copies, {"same": (2 * MIB - 128, False)})
        with self.assertRaisesRegex(ValueError, "IMAGE_COUNT"):
            estimate(copies + copies[:1], {"same": (448, True)})

    def test_per_file_limit(self):
        row = [{"model": "one"}]
        for matrix, size in ((True, 32 * MIB), (False, 32 * MIB - 129)):
            self.assertEqual(estimate(row, {"one": (size, matrix)}), 32 * MIB)
            with self.assertRaisesRegex(ValueError, "OSD_DRAFT_TOO_LARGE"):
                estimate(row, {"one": (size + 1, matrix)})

    def test_total_limit_plus_one(self):
        rows = [{"model": "first"}] * 3 + [{"model": "second"}, {"model": "third"}]
        sizes = {"first": (32 * MIB, True), "second": (16 * MIB, True), "third": (16 * MIB - 129, False)}
        self.assertEqual(estimate(rows, sizes), 128 * MIB)
        sizes["second"] = (16 * MIB + 1, True)
        with self.assertRaisesRegex(ValueError, "IMAGE_BYTES"):
            estimate(rows, sizes)
