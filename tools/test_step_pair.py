"""Check the STEP control points without a native CAD reader."""
from hashlib import sha256
import unittest

from step_pair import POINTS, step_assembly
from verify_base_points import EXAMPLE, tetrahedron
from verify_milling_worker import IDENTITY
from verify_step_pair import geometry, transform
from verify_step_units import measure


class StepPairTests(unittest.TestCase):
    def test_one_definition_two_placements(self):
        data = step_assembly()
        self.assertEqual((EXAMPLE / "pair.step").read_bytes(), data)
        self.assertEqual(sha256(data).hexdigest(), "ba441a7c8096fdaf5e0a82a1860688ba11be547af091eb50131e10b2ef5db2e0")
        self.assertEqual(data.count(b"=FACETED_BREP("), 1)
        self.assertEqual(data.count(b"=NEXT_ASSEMBLY_USAGE_OCCURRENCE("), 2)
        self.assertIn(b"SI_UNIT(.MILLI.,.METRE.)", data)

    def test_only_si_prefix_changes(self):
        for unit, prefix in (("cm", b".CENTI."), ("m", b"$")):
            data = step_assembly(unit)
            self.assertEqual(data, step_assembly().replace(b".MILLI.", prefix))
            self.assertNotEqual(data, step_assembly())
        with self.assertRaises(KeyError):
            step_assembly("unknown")

    def test_length_and_translation_must_scale_together(self):
        for i in range(2):
            shift = transform((0, 0, 0), i)

            def sample(length_scale, shift_scale):
                points = [tuple((v-t)*length_scale + t*shift_scale for v, t in zip(transform(p, i), shift))
                          for p in POINTS]
                data = tetrahedron(points, IDENTITY)
                return data[:105] + bytes([6]) + bytes(64) + data[105:]

            self.assertEqual(measure(sample(10, 10), i, 10)[:2], ((50, 70, 110), tuple(10*v for v in shift)))
            for scales in ((1, 10), (10, 1), (1000, 1000)):
                with self.assertRaises(ValueError):
                    measure(sample(*scales), i, 10)
            with self.assertRaises(ValueError):
                geometry(sample(10, 10), i)

    def test_distinguishes_swapped_and_doubled_poses(self):
        for index, first in enumerate(((11, 22, 33), (-14, 9, 44))):
            points = [transform(p, index) for p in POINTS]
            self.assertEqual(first, points[0])
            data = tetrahedron(points, IDENTITY)
            sample = data[:105] + bytes([6]) + bytes(64) + data[105:]
            self.assertEqual(geometry(sample, index), (12, 0, 4, data))
            with self.assertRaises(ValueError):
                geometry(sample, 1-index)
            twice = tetrahedron([transform(p, index) for p in points], IDENTITY)
            with self.assertRaises(ValueError):
                geometry(sample[:170] + twice[105:], index)
