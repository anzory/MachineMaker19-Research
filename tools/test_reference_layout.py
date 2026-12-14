"""Nested MM-09 controls for assembly-zero and local images, without an installation."""
from copy import deepcopy
import unittest

from verify_reference_layout import EXAMPLE, load, localize, transform, verify_case


class ReferenceLayoutTests(unittest.TestCase):
    def setUp(self):
        self.example = load(EXAMPLE / "reference-nested.json")
        self.job = load(EXAMPLE / "nested-job.json")
        nodes = load(EXAMPLE / "nested.mm.json")["nodes"]
        layout = self.job["layout"]
        targets = {a["nodeId"]: a["target"] for a in layout["bindings"]}
        self.preview = dict(nodes=layout["nodes"], assignments=[
            dict(nodeId=n["id"], target=targets[n["id"]], model=n["model"]) for n in nodes if n["model"]])
        self.samples = load(EXAMPLE / "reference-points.json")
        self.ref = self.samples[0]["referencePoints"]
        self.assembly = self.example["assemblyPoses"]
        self.routes, self.local, self.base = verify_case(self.preview, self.job, self.samples[0], self.example)

    def test_orders_and_control_points(self):
        for sample in self.samples:
            routes, poses, _ = verify_case(self.preview, self.job, sample, self.example)
            shuffled = deepcopy(self.assembly)
            shuffled["placements"].reverse()
            explicit = deepcopy(poses)
            explicit["placements"].reverse()
            saved = deepcopy((shuffled, explicit))
            result = localize(routes, sample["referencePoints"], shuffled, explicit=explicit)
            self.assertEqual(result, poses)
            self.assertEqual(saved, (shuffled, explicit))

    def test_rotation_and_double_shift(self):
        row = self.local["placements"][2]
        self.assertEqual(row["nodeId"], "/Items/0/Items/1")
        self.assertEqual(transform(row["matrixRowMajor"], (2, 3, 5)), (12, -7, 25))
        twice = localize(self.routes, self.ref, dict(self.local, frame="assembly-zero"))
        self.assertEqual(transform(twice["placements"][2]["matrixRowMajor"], (2, 3, 5)), (-113, 33, -500))
        with self.assertRaisesRegex(ValueError, "REFERENCE_CONFLICT"):
            localize(self.routes, self.ref, self.assembly, explicit=twice)

    def test_reject_one_wrong_occurrence_including_empty(self):
        for i in range(len(self.routes)):
            wrong = deepcopy(self.local)
            wrong["placements"][i]["matrixRowMajor"][3] += 1
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, "REFERENCE_CONFLICT"):
                localize(self.routes, self.ref, self.assembly, explicit=wrong)

    def test_same_mesh_different_occurrences(self):
        wrong = deepcopy(self.local)
        x, z = wrong["placements"][1:3]
        x["matrixRowMajor"], z["matrixRowMajor"] = z["matrixRowMajor"], x["matrixRowMajor"]
        with self.assertRaisesRegex(ValueError, "REFERENCE_CONFLICT"):
            localize(self.routes, self.ref, self.assembly, explicit=wrong)

    def test_wrong_space_or_units(self):
        for bad in (self.local, self.base, None, dict(self.assembly, units="in"), dict(self.assembly, extra=0)):
            with self.assertRaisesRegex(ValueError, "POSE_FORMAT"):
                localize(self.routes, self.ref, bad)
        for bad in (None, self.assembly, self.base):
            with self.assertRaisesRegex(ValueError, "POSE_FORMAT"):
                localize(self.routes, self.ref, self.assembly, explicit=bad)

    def test_missing_duplicate_unknown_id(self):
        rows = self.assembly["placements"]
        for bad in (rows[1:], rows + rows[:1], rows[1:] + [dict(rows[0], nodeId="/Items/0")]):
            with self.assertRaisesRegex(ValueError, "POSE_(FORMAT|INCOMPLETE)"):
                localize(self.routes, self.ref, dict(self.assembly, placements=bad))

    def test_invalid_matrix(self):
        for index, value in ((0, -1), (0, 0), (0, True), (7, float("inf")), (15, 2)):
            bad = deepcopy(self.assembly)
            bad["placements"][0]["matrixRowMajor"][index] = value
            with self.assertRaisesRegex(ValueError, "POSE_FORMAT"):
                localize(self.routes, self.ref, bad)

    def test_nonfinite_difference(self):
        ref = dict(self.ref, spindleFace=[1e308, 0, 0], tableCenter=[-1e308, 0, 0])
        with self.assertRaisesRegex(ValueError, "REFERENCE_FORMAT"):
            localize(self.routes, ref, self.assembly)
        bad = deepcopy(self.assembly)
        bad["placements"][0]["matrixRowMajor"][3] = 1e308
        with self.assertRaisesRegex(ValueError, "REFERENCE_FORMAT"):
            localize(self.routes, dict(self.ref, tableCenter=[-1e308, 0, 0]), bad)
