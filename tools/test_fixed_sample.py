"""Verify the frozen MCP fixture without loading CAM, MachineCore or a server."""
import unittest

from verify_fixed_transfer import EXAMPLE, inspect, snapshot


class FixedSampleTests(unittest.TestCase):
    def test_exact_worker_output(self):
        fixture = EXAMPLE / "fixed-x-mcp20"
        name = "MM_f9fa73a4f7aa4744b339eace252650dc"
        expected = {
            name + ".xml": "db76d82563880c9500e046440e8f6f530a3cbf8ab7dd823314a82f4de438806e",
            "Images/X.osd": "6d8b307fcda6465add8c06c8a23511628d0fbcf9c32495fd4ec69597398fdaef",
            "Images/XPartC713CF9B4B007470.osd": "d8be531d3626ebf6fee47de72d1a2fa9d3fe9420161c3bbca0a1fb84dd285508",
            "Images/XPart129E9A0A9CFE657C.osd": "34c68aa9b14349f818490506f223e94e912a194f80aaa318542f327aef08e432",
        }
        self.assertEqual(snapshot(fixture), expected)
        job, plan, error = inspect(fixture)
        self.assertEqual(job["id"], name)
        self.assertEqual(job["guid"], "{d6f18944-bab0-4740-909b-855186436ceb}")
        self.assertEqual(len(plan), 3)
        self.assertLessEqual(error, 1e-8)
