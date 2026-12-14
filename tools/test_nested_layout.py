"""Verify the nested exchange fixture without MachineCore or a local MCP installation."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from verify_fixed_plan import plan_images
from verify_nested_layout import EMPTY, EXAMPLE, OLD, POINTS, load, prepare, split_pose


class NestedLayoutTests(unittest.TestCase):
    def test_routes_follow_occurrences(self):
        manifest = load(EXAMPLE / "nested.mm.json")
        job = load(EXAMPLE / "nested-job.json")
        targets = {b["nodeId"]: b["target"] for b in job["layout"]["bindings"]}
        rows = [dict(nodeId=n["id"], target=targets[n["id"]]) for n in manifest["nodes"] if n["model"]]
        self.assertEqual(len(manifest["nodes"]), 11)
        self.assertEqual(len(rows), 8)
        self.assertEqual(set(targets), {a["nodeId"] for a in rows})
        preview = dict(nodes=job["layout"]["nodes"], assignments=rows)
        expected = [{k: r[k] for k in ("nodeId", "target", "image", "fixedId")} for r in job["expected"]]
        self.assertEqual(plan_images(preview, job["fixedNodeIds"], job["allowEmptyAxes"], ["/Items/2"]), expected)
        self.assertEqual(len({r["image"] for r in expected}), 8)
        self.assertEqual(sum(r["fixedId"] is not None for r in expected), 5)

    def test_base_points_are_independent_of_source_matrix(self):
        with TemporaryDirectory() as temp:
            _, manifest, raw = prepare(Path(temp) / "nested")
        for data in raw.values():
            self.assertEqual(split_pose(data)[1], list(OLD))
        models = {n["id"]: n["model"] for n in manifest["nodes"] if n["model"]}
        job = load(EXAMPLE / "nested-job.json")
        world = {a["nodeId"]: a["matrixRowMajor"] for a in job["basePoses"]["placements"]}
        self.assertEqual(set(world), set(models))
        for route in job["expected"]:
            key = route["nodeId"]
            m = world[key]
            self.assertEqual(route["localZ"] + (400 if route["target"] == "Z" else 0), m[11])
            if models[key] == EMPTY:
                self.assertIsNone(route["firstInBase"])
                continue
            x, y, z = POINTS[models[key]][0]
            first = [x*m[i] + y*m[i+1] + z*m[i+2] + m[i+3] for i in (0, 4, 8)]
            self.assertEqual(first, route["firstInBase"])
