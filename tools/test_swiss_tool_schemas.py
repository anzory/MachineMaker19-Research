"""Exercise tools/list validation without launching MCP or creating geometry."""
import unittest

import verify_swiss_manual_b_mcp as manual
import verify_swiss_osd_images as images


def image_schemas(count=6):
    common = dict(path=dict(type="string"), manifestSha256=dict(type="string"),
                  setup={}, assemblyToX1={}, bindings={})
    options = [
        ("groupByBranch", dict(type="boolean", default=False)),
        ("rebaseTranslations", dict(type="boolean", default=False)),
        ("rebaseOrientations", dict(type="boolean", default=False)),
        ("holderSnaps", dict(default=None)),
        ("checkSeparation", dict(type="boolean", default=False)),
        ("swissHeadAnglesDeg", dict(type=["null", "array"], items=dict(type="number"), default=None)),
    ]
    return {
        images.TOOL: dict(properties=common | dict(reversed(options[:count])), required=list(common)),
        "preview_swiss_osd_package": dict(properties=common | {"holderSnaps": dict(default=None)}),
    }


class SwissToolSchemas(unittest.TestCase):
    def test_manual_pose_is_optional(self):
        schema = dict(properties=dict(setup={}), required=["setup"])
        manual.check_schema(schema)
        schema["properties"]["basePose"] = dict(default=None)
        manual.check_schema(schema)
        schema["required"].append("basePose")
        with self.assertRaises(ValueError):
            manual.check_schema(schema)

    def test_manual_unknown_or_non_null_pose(self):
        for field in ({"pose": {}}, {"basePose": dict(default={})}):
            with self.subTest(field=field), self.assertRaises(ValueError):
                manual.check_schema(dict(properties={"setup": {}} | field, required=["setup"]))

    def test_image_revisions_ignore_property_order(self):
        for count in range(7):
            with self.subTest(count=count):
                images.check_schema(image_schemas(count))

    def test_image_signature_drift(self):
        for change in (
            lambda s: s["required"].append("holderSnaps"),
            lambda s: s["properties"].pop("setup"),
            lambda s: s["properties"].pop("groupByBranch"),
            lambda s: s["properties"].update(unknown={}),
            lambda s: s["properties"].update(path=dict(type="number")),
            lambda s: s["properties"]["rebaseOrientations"].update(type="string"),
            lambda s: s["properties"]["checkSeparation"].update(default=True),
            lambda s: s["properties"]["holderSnaps"].update(default=[]),
            lambda s: s["properties"]["swissHeadAnglesDeg"].update(type="array"),
            lambda s: s["properties"]["swissHeadAnglesDeg"]["items"].update(type="string"),
        ):
            schemas = image_schemas()
            change(schemas[images.TOOL])
            with self.subTest(schema=schemas[images.TOOL]), self.assertRaises(ValueError):
                images.check_schema(schemas)


if __name__ == "__main__":
    unittest.main()
