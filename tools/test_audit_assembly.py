import contextlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import audit_assembly


class AssemblyAuditTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.export = self.root / "export"
        self.export.mkdir()
        self.tree = self.export / "sample.step.JSON"

    def run_audit(self, source, *args):
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            status = audit_assembly.main([str(source), *args])
        return status, json.loads(stdout.getvalue())

    def write_tree(self, tree):
        self.tree.write_text(json.dumps(tree), encoding="utf-8-sig")

    def test_existing_tree_needs_no_installation_and_must_reference_a_model(self):
        self.write_tree({"Name": "Assembly", "Items": ""})
        status, report = self.run_audit(self.tree)
        self.assertEqual(status, 2)
        self.assertEqual(report["errors"], [{"code": "no_models"}])
        (self.export / "one.osd").write_bytes(b"fixture")
        self.write_tree({"Name": "Assembly", "Model": "one.osd", "Items": ""})
        with patch.object(audit_assembly, "default_machine_maker", side_effect=AssertionError):
            status, report = self.run_audit(self.tree)
        self.assertEqual(status, 0)
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["counts"]["present_osd"], 1)

    def test_internal_and_repeated_models_and_missing_reference(self):
        (self.export / "models").mkdir()
        (self.export / "models/one.osd").touch()
        self.write_tree({"Name": "Assembly", "Model": r"models\one.osd", "Items": [
            "", {"Name": "Missing", "Model": "missing.osd"},
            {"Name": "Shared", "Model": "models/one.osd", "Items": ""},
        ]})

        with patch.object(audit_assembly, "default_machine_maker", side_effect=AssertionError):
            status, report = self.run_audit(self.tree)
        self.assertEqual(status, 2)
        self.assertEqual(report["counts"], dict(nodes=3, distinct_osd=2, present_osd=1,
                                               model_references=3, missing_references=1,
                                               invalid_references=0))
        self.assertEqual([(node["path"], node["parent"], node["child_index"]) for node in report["nodes"]],
                         [("", None, None), ("/Items/1", "", 1), ("/Items/2", "", 2)])
        self.assertEqual(report["nodes"][0]["Model"], r"models\one.osd")
        self.assertEqual(report["nodes"][2]["Name"], "Shared")
        self.assertEqual(report["errors"], [
            dict(code="missing_osd", path="/Items/1", Model="missing.osd"),
        ])

    def test_absolute_and_traversing_paths_are_invalid(self):
        (self.root / "outside.osd").touch()
        paths = ["../outside.osd", r"C:\outside.osd", r"\outside.osd", r"C:outside.osd",
                 str(self.root / "outside.osd"), r"n\..\p.osd", "file.osd:extra.osd", "NUL.osd"]
        self.write_tree({"Items": [{"Model": path} for path in paths]})
        status, report = self.run_audit(self.tree)
        self.assertEqual(status, 2)
        self.assertEqual([(error["code"], error["path"]) for error in report["errors"]],
                         [("invalid_model_path", f"/Items/{index}") for index in range(len(paths))])

    def test_collects_converter_errors_from_both_directories(self):
        (self.export / "one.osd").touch()
        self.write_tree({"Name": "Assembly", "Model": "one.osd"})
        (self.root / "sample(LogSTEP).txt").write_bytes(
            "Legend\n    ERR: legend entry\nERR: Ошибка преобразования\n".encode("cp1251"))
        (self.export / "(LogSTEP).txt").write_text("ERR: Unicode error\n", encoding="utf-8-sig")
        status, report = self.run_audit(self.tree)
        self.assertEqual(status, 2)
        self.assertEqual([e["code"] for e in report["errors"]], ["converter_error", "converter_error"])
        self.assertEqual([log["errors"] for log in report["logs"]],
                         [[dict(line=3, message="ERR: Ошибка преобразования")],
                          [dict(line=1, message="ERR: Unicode error")]])

    def test_ch_selection_and_failure_keep_original_models(self):
        for name in ("broken.osd", "fine.osd", "other.osd"):
            (self.export / name).write_bytes(b"original")
        self.write_tree({"Model": "broken.osd", "Items": [
            {"Model": "fine.osd"}, {"Model": "fine.osd"}, {"Model": "other.osd"},
        ]})
        calls = []

        def fake_ch(root, model):
            self.assertEqual(root, self.root)
            self.assertFalse(model.is_relative_to(self.export))
            calls.append(model.name)
            model.write_bytes(b"working copy")
            if model.name == "broken.osd":
                raise RuntimeError("decomposition failed")
            hull = model.with_suffix(".ch")
            hull.write_bytes(b"hull")
            return hull

        with patch.object(audit_assembly, "generate_ch", fake_ch):
            status, report = self.run_audit(
                self.tree, "--machine-maker", str(self.root),
                "--ch", "broken.osd", "--ch", "fine.osd", "--ch", "fine.osd",
            )
        self.addCleanup(shutil.rmtree, report["ch_work_dir"])
        self.assertEqual(status, 2)
        self.assertEqual(calls, ["broken.osd", "fine.osd"])
        self.assertEqual([(row["Model"], row["status"]) for row in report["ch"]],
                         [("broken.osd", "error"), ("fine.osd", "ok")])
        self.assertEqual((self.export / "fine.osd").read_bytes(), b"original")
        self.assertEqual((self.export / "broken.osd").read_bytes(), b"original")
        calls.clear()
        with patch.object(audit_assembly, "generate_ch", fake_ch):
            status, report = self.run_audit(self.tree, "--machine-maker", str(self.root), "--ch-all")
        self.addCleanup(shutil.rmtree, report["ch_work_dir"])
        self.assertEqual(status, 2)
        self.assertEqual(calls, ["broken.osd", "fine.osd", "other.osd"])

    def test_export_copies_input_and_reports_log_when_export_fails(self):
        cad = self.root / "sample.step"
        cad.write_bytes(b"source")

        def fake_export(root, copied_cad, out):
            self.assertEqual(root, self.root)
            self.assertNotEqual(copied_cad, cad)
            self.assertEqual(copied_cad.read_bytes(), cad.read_bytes())
            copied_cad.write_bytes(b"converted")
            (copied_cad.parent / "(LogSTEP).txt").write_text("ERR: conversion failed\n", encoding="utf-8")
            raise RuntimeError("ConvertToExplorer failed")

        with patch.object(audit_assembly, "export_cad", fake_export):
            status, report = self.run_audit(cad, "--export", "--machine-maker", str(self.root))
        self.addCleanup(shutil.rmtree, report["work_dir"])
        self.assertEqual(status, 1)
        self.assertEqual([error["code"] for error in report["errors"]],
                         ["export_failed", "converter_error", "fatal"])
        self.assertEqual(cad.read_bytes(), b"source")


if __name__ == "__main__":
    unittest.main()
