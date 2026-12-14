"""Test raw manifest bytes and the proposed layout pin without a CAD installation."""
from hashlib import sha256
import json
import unittest

from verify_manifest_pin import FORMAT, MISMATCH, cases, check_pin, images, samples, verify


class ManifestPinTests(unittest.TestCase):
    def test_shared_results(self):
        verify()

    def test_only_placements_swapped(self):
        inputs = samples()
        a, b = [json.loads(inputs[key]) for key in "ab"]
        for key, doc in zip("ab", (a, b)):
            self.assertEqual(len(inputs[key]), 608)
            self.assertNotIn(b"\r", inputs[key])
            self.assertTrue(inputs[key].endswith(b"\n"))
            self.assertEqual([m["sha256"] for m in doc["models"]],
                             [sha256(data).hexdigest() for data in images(key)])
        self.assertNotEqual(a, b)
        first, second = a["models"]
        first["sha256"], second["sha256"] = second["sha256"], first["sha256"]
        self.assertEqual(a, b)

    def test_byte_changes_preserve_json(self):
        inputs = samples()
        for name in ("bom", "crlf", "space"):
            self.assertEqual(json.loads(inputs[name]), json.loads(inputs["a"]))
            self.assertNotEqual(inputs[name], inputs["a"])

    def test_repeated_key_and_missing_files(self):
        inputs = samples()
        plans = {case: plan for case, _, plan in cases(inputs)}
        self.assertEqual(json.loads(plans["duplicate"]), json.loads(plans["a"]))
        with self.assertRaisesRegex(ValueError, FORMAT):
            check_pin(inputs["a"], plans["duplicate"])
        with self.assertRaisesRegex(ValueError, MISMATCH):
            check_pin(inputs["b"], plans["a"])
