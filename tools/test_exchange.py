import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest

import audit_assembly


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.tree = self.root / "sample.step.JSON"
        self.model = self.root / "shared.osd"
        self.model.write_bytes(b"synthetic geometry")
        self.tree.write_text(json.dumps({"Name": "База", "Model": "shared.osd", "Items": [
            "", {"Name": "Копия", "Model": "shared.osd"},
            {"Name": "Пропуск", "Model": "absent.osd"},
            {"Model": "../unknown.osd"}]}))

    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            status = audit_assembly.main([str(self.tree), *args])
        return status, json.loads(stream.getvalue())

    def test_explicit_opt_in_and_no_overwrite(self):
        status, local = self.invoke()
        self.assertEqual(status, 2)
        self.assertNotIn("exchange_path", local)
        self.assertFalse(list(self.root.glob("*.mm.json")))
        _, published = self.invoke("--exchange")
        path = Path(published["exchange_path"])
        before = path.read_bytes()
        status, report = self.invoke("--exchange")
        self.assertEqual(status, 1)
        self.assertEqual(report["errors"][-1]["code"], "fatal")
        self.assertEqual(path.read_bytes(), before)

    def test_occurrences_and_diagnostics(self):
        (self.root / "LogSTEP.txt").write_text("ERR: raw local text")
        status, local = self.invoke("--exchange")
        self.assertEqual(status, 2)
        raw = Path(local["exchange_path"]).read_text(encoding="utf-8")
        self.assertNotIn("raw local text", raw)
        self.assertNotIn("../", raw)
        self.assertNotIn(self.root.name, raw)
        data = json.loads(raw)
        self.assertEqual(data["schema"], "mm.assembly/1")
        self.assertEqual(len(data["nodes"]), 4)
        self.assertEqual(data["nodes"][1], dict(id="/Items/1", parent="", name="Копия", model="shared.osd"))
        self.assertEqual(data["nodes"][0]["model"], "shared.osd")
        self.assertIsNone(data["nodes"][3]["model"])
        self.assertEqual(len(data["models"]), 2)
        self.assertEqual(data["models"][0]["sha256"], hashlib.sha256(self.model.read_bytes()).hexdigest())
        self.assertIsNone(data["models"][1]["sha256"])
        self.assertEqual(data["diagnostics"], [dict(code="converter_error", line=1),
            dict(code="missing_osd", line=None), dict(code="invalid_model_path", line=None)])

    def test_limit_is_checked_only_for_exchange(self):
        self.tree.write_text(json.dumps({"Items": [{"Model": f"p{i}.osd"} for i in range(513)]}))
        self.assertEqual(self.invoke()[0], 2)
        status, report = self.invoke("--exchange")
        self.assertEqual(status, 1)
        self.assertIn("512 models", report["errors"][-1]["message"])
        self.assertFalse(list(self.root.glob("*.mm.json")))
