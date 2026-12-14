"""Exercise STEP unit confirmation with synthetic packages and raw byte hashes."""

from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from step_confirmation import Session


def manifest_bytes(document):
    return json.dumps(document, separators=(",", ":")).encode("utf-8")


class StepConfirmationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.scratch = root / "scratch"
        self.output = root / "output"
        self.scratch.mkdir()
        self.output.mkdir()
        self.session = Session(self.scratch, self.output)
        self.path = self.scratch / "MachineMakerStepJob-synthetic" / "pair.mm.json"
        self.path.parent.mkdir()

        self.models = {
            "0123456789abcdef0123456789abcdef.OSD": b"synthetic-model-A\x00",
            "fedcba9876543210fedcba9876543210.OSD": b"synthetic-model-B\x00",
        }
        nodes = [dict(id="", parent=None, name="Pair", model=None)]
        models = []
        for index, (name, data) in enumerate(self.models.items()):
            (self.path.parent / name).write_bytes(data)
            models.append(dict(path=name, sha256=sha256(data).hexdigest(), ch="not_requested"))
            nodes.append(dict(id=f"/Items/{index}", parent="", name=f"Part {index}", model=name))
        self.document = dict(schema="mm.assembly/1", units="unknown", nodes=nodes,
                             models=models, diagnostics=[])
        self.summary = dict(manifestPath=str(self.path),
                            sourceSha256=sha256(b"synthetic STEP source").hexdigest(),
                            temporary=True, units="unknown", nodeCount=len(nodes),
                            modelCount=len(models), geometryChecked=False)

    def register_fixture(self):
        raw = manifest_bytes(self.document)
        self.path.write_bytes(raw)
        self.summary.update(manifestSha256=sha256(raw).hexdigest(),
                            diagnosticCount=len(self.document["diagnostics"]))
        self.session.register(self.summary)

    def assert_rejected(self, session, path, digest, *units):
        with self.assertRaises(ValueError):
            session.confirm(str(path), digest, *units)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_substituted_model(self):
        self.register_fixture()
        first, second = self.models
        (self.path.parent / first).write_bytes(self.models[second])
        self.assert_rejected(self.session, self.path, self.summary["manifestSha256"], "mm")

    def test_converter_error(self):
        self.document["diagnostics"] = [dict(code="converter_error", line=3)]
        with self.assertRaises(ValueError):
            self.register_fixture()
            self.session.confirm(str(self.path), self.summary["manifestSha256"], "mm")
        self.assertEqual(list(self.output.iterdir()), [])

    def test_other_session_cannot_confirm_registered_package(self):
        self.register_fixture()
        other_session = Session(self.scratch, self.output)
        self.assert_rejected(other_session, self.path, self.summary["manifestSha256"], "mm")

    def test_unregistered_copy_in_scratch(self):
        self.register_fixture()
        copied_dir = copytree(self.path.parent, self.scratch / "MachineMakerStepJob-copy")
        self.assert_rejected(self.session, copied_dir / self.path.name, self.summary["manifestSha256"], "mm")

    def test_units_must_be_explicit_millimetres(self):
        self.register_fixture()
        digest = self.summary["manifestSha256"]
        self.assert_rejected(self.session, self.path, digest)
        for units in (None, "", "unknown", "cm", "m", "MM"):
            with self.subTest(units=units):
                self.assert_rejected(self.session, self.path, digest, units)

    def test_edited_manifest_rejected_with_old_and_new_hash(self):
        self.register_fixture()
        self.document["nodes"][1]["name"] = "Edited part name"
        edited = manifest_bytes(self.document)
        self.path.write_bytes(edited)
        for digest in (self.summary["manifestSha256"], sha256(edited).hexdigest()):
            with self.subTest(digest=digest):
                self.assert_rejected(self.session, self.path, digest, "mm")

    def test_missing_model(self):
        self.register_fixture()
        (self.path.parent / next(iter(self.models))).unlink()
        self.assert_rejected(self.session, self.path, self.summary["manifestSha256"], "mm")

    def test_receipt_is_not_a_mutable_reference(self):
        self.register_fixture()
        self.summary["manifestSha256"] = "0" * 64
        self.assert_rejected(self.session, self.path, self.summary["manifestSha256"], "mm")
        with self.assertRaises(ValueError):
            self.session.register(self.summary)

    def test_late_write_failure_leaves_no_partial_package(self):
        self.register_fixture()
        original_open = Path.open

        def fail_manifest(path, mode="r", *args, **kwargs):
            if mode == "xb" and path.name == self.path.name and path.is_relative_to(self.output):
                self.assertEqual({p.name for p in path.parent.iterdir()}, set(self.models))
                raise OSError("synthetic write failure")
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", fail_manifest), self.assertRaisesRegex(OSError, "synthetic write failure"):
            self.session.confirm(str(self.path), self.summary["manifestSha256"], "mm")
        self.assertEqual(list(self.output.iterdir()), [])
        self.assertEqual(self.path.read_bytes(), manifest_bytes(self.document))

    def test_same_input_returns_disjoint_copies(self):
        self.register_fixture()
        outputs = [self.session.confirm(str(self.path), self.summary["manifestSha256"], "mm") for _ in range(2)]
        first, second = [Path(report["manifestPath"]) for report in outputs]
        self.assertNotEqual(first.parent, second.parent)
        self.assertEqual(outputs[0]["manifestSha256"], outputs[1]["manifestSha256"])
        self.assertEqual(first.read_bytes(), second.read_bytes())
        name, raw = next(iter(self.models.items()))
        (first.parent / name).write_bytes(b"edited")
        self.assertEqual((second.parent / name).read_bytes(), raw)
        self.assertEqual((self.path.parent / name).read_bytes(), raw)

    def test_confirm_copies_models_and_changes_only_manifest_units(self):
        self.register_fixture()
        original = self.path.read_bytes()
        report = self.session.confirm(str(self.path), self.summary["manifestSha256"], "mm")
        confirmed = Path(report["manifestPath"])
        self.assertTrue(confirmed.is_absolute())
        self.assertTrue(confirmed.is_relative_to(self.output))
        self.assertNotEqual(confirmed.parent, self.path.parent)
        updated = confirmed.read_bytes()
        self.assertEqual(report, dict(sourceSha256=self.summary["sourceSha256"],
                                      inputManifestSha256=sha256(original).hexdigest(),
                                      manifestPath=str(confirmed), manifestSha256=sha256(updated).hexdigest(),
                                      units="mm", temporary=True))
        self.assertIs(report["temporary"], True)
        self.assertEqual(json.loads(updated), dict(self.document, units="mm"))
        self.assertEqual(updated, original.replace(b'"units":"unknown"', b'"units":"mm"', 1))
        self.assertEqual({path.name for path in confirmed.parent.iterdir()}, {confirmed.name, *self.models})
        self.assertEqual(self.path.read_bytes(), original)
        for name, data in self.models.items():
            self.assertEqual((self.path.parent / name).read_bytes(), data)
            self.assertEqual((confirmed.parent / name).read_bytes(), data)
