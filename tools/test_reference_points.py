"""Pure arithmetic checks for the two synthetic reference point examples."""
from copy import deepcopy
import json
import unittest

from verify_reference_points import EXAMPLE, ZERO, Z400, add, prepare, sub


class ReferenceTests(unittest.TestCase):
    examples = json.loads((EXAMPLE / "reference-points.json").read_text(encoding="utf-8"))

    def test_equivalent_chains(self):
        for sample in self.examples:
            ref = sample["referencePoints"]
            for method in ("axes", "holders"):
                joints, local = prepare(ref, method)
                self.assertEqual(add(joints["Z"], joints["Tool"]), ZERO)
                self.assertEqual(add(add(joints["Y"], joints["X"]), joints["Workpiece"]),
                                 tuple(sample["workpieceBase"]))
                original = deepcopy(local)
                self.assertEqual(prepare(ref, method, local), (joints, original))
                self.assertEqual(local, original)

    def test_first_holder_pose(self):
        joints, local = prepare(self.examples[0]["referencePoints"], "holders")
        self.assertEqual(joints["Z"], Z400)
        self.assertEqual(local["Z"][3:12:4], [15, -9, -380])
        self.assertEqual(sub((12, -7, 25), (125, -40, 525)), (-113, 33, -500))

    def test_second_table_pose_and_conflict(self):
        ref = self.examples[1]["referencePoints"]
        joints, local = prepare(ref, "axes")
        self.assertEqual(joints["Y"], (-160, 150, -415))
        self.assertEqual(local["X"][3:12:4], [35, -90, -65])
        self.assertEqual(add((12, 34, 56), local["X"][3:12:4]), (47, -56, -9))
        # For this identity-oriented X sample, substituting the Base pose is a conflict.
        local["X"][3:12:4] = [-125, 60, -480]
        with self.assertRaisesRegex(ValueError, "REFERENCE_CONFLICT"):
            prepare(ref, "axes", local)

    def test_reject_ambiguous_frames(self):
        ref = self.examples[0]["referencePoints"]
        for invalid in [None, {}, dict(ref, units="unknown"), dict(ref, frame="Base"),
                        dict(ref, tableCenter=[1, 2]), dict(ref, spindleFace=[1, False, 2]),
                        dict(ref, tableCenter=[1, 2, float("nan")]), dict(ref, extra=0)]:
            with self.assertRaisesRegex(ValueError, "REFERENCE_FORMAT"):
                prepare(invalid, "axes")
