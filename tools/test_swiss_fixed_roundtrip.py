"""Check the MM-08 fixed-head structure using small, in-memory XML fragments."""

import unittest
from xml.etree import ElementTree as ET


MACHINE = "SCType[@Type='SwissLathe2ChannelTemplate']"
SOCKET = "Schema/AxisY1/AxisX1/ODTools/ODDriveToolsBlock/ODDriveTools/ODDriveSocket1"
HEAD = "SCType[@ID='TestFixedHead']"
SELECTOR = f"{MACHINE}/{SOCKET}/ODSelector1"
SUBMACHINE = f"{MACHINE}/SubMachinesList/SCType[@ID='FixedRearSub']"

FIXED_HEAD = """
<SCType ID="TestFixedHead" Type="TMachineNode">
  <SCType ID="FixedMill" Type="TODMillTool">
    <ToolNumber DefaultValue="[Parameters.BlockNumber]" />
    <Matrix><SCType ID="T1" Type="TRotateX" DefaultValue="270" /></Matrix>
  </SCType>
  <SCType ID="FixedRearGroup" Type="TMachineNode">
    <Matrix><SCType ID="T1" Type="TTranslateY" DefaultValue="10" /></Matrix>
    <SCType ID="FixedBack12" Type="TFrontDriveMillHolder">
      <ToolNumber DefaultValue="12" />
      <Matrix><SCType ID="T1" Type="TRotateX" DefaultValue="90" /></Matrix>
    </SCType>
  </SCType>
</SCType>
"""

FIXED_SELECTOR = """
<ODSelector1>
  <ActiveNode DefaultValue="TestHead" />
  <SCType ID="TestHead" Type="TestFixedHead" />
</ODSelector1>
"""

FIXED_SUBMACHINE = """
<SCType ID="FixedRearSub" Type="SubMachine">
  <ToolNode DefaultValue="FixedRearGroup" />
  <WrkNode DefaultValue="SubSpindle" />
  <Channel DefaultValue="1" />
  <XAxisID DefaultValue="AxisX1" />
  <YAxisID DefaultValue="AxisY1" />
  <ZAxisID DefaultValue="AxisZ2" />
  <ToolAxisID{tool_axis_attribute} />
  <OriginG54BaseNode DefaultValue="AxisZ2" />
</SCType>
"""


def collection(initial_angle, head, selector, submachine):
    return ET.fromstring(f"""
    <SCCollection>
      {head}
      <SCType ID="SyntheticSwiss" Type="SwissLathe2ChannelTemplate">
        <MachineDimensions><ODDriveTools><Tool1>
          <N DefaultValue="12" />
          <X DefaultValue="16" />
          <Y DefaultValue="-3" />
          <Z DefaultValue="8" />
          <Enabled DefaultValue="True" />
        </Tool1></ODDriveTools></MachineDimensions>
        <MachineStateParameters><AxisBPos>
          <AxisControl DefaultValue="Manual" />
          <InitialValue DefaultValue="{initial_angle}" />
        </AxisBPos></MachineStateParameters>
        <Schema><ImageFile DefaultValue="Images/Base.osd" />
          <AxisY1><AxisX1><ODTools><ODDriveToolsBlock><ODDriveTools>
          <ODDriveSocket1>{selector}</ODDriveSocket1>
        </ODDriveTools></ODDriveToolsBlock></ODTools></AxisX1></AxisY1></Schema>
        <SubMachinesList>{submachine}</SubMachinesList>
      </SCType>
    </SCCollection>
    """)


class SwissFixedRoundTripTests(unittest.TestCase):
    def one(self, parent, path):
        nodes = parent.findall(path)
        self.assertEqual(len(nodes), 1, path)
        return nodes[0]

    def assert_fields(self, parent, expected):
        for field, value in expected.items():
            self.assertEqual(self.one(parent, field).get("DefaultValue"), value, field)

    def assert_tool_position(self, root, initial_angle):
        machine = self.one(root, MACHINE)
        self.assert_fields(self.one(machine, "MachineStateParameters/AxisBPos"), {
            "AxisControl": "Manual", "InitialValue": str(initial_angle),
        })
        self.assert_fields(self.one(machine, "MachineDimensions/ODDriveTools/Tool1"), {
            "N": "12", "X": "16", "Y": "-3", "Z": "8", "Enabled": "True",
        })

    def assert_fixed_structure(self, root):
        head = self.one(root, HEAD)
        machine = self.one(root, MACHINE)
        self.assertLess(list(root).index(head), list(root).index(machine))
        self.assertEqual(head.get("Type"), "TMachineNode")

        front = self.one(head, "SCType[@ID='FixedMill'][@Type='TODMillTool']")
        self.assert_fields(front, {
            "ToolNumber": "[Parameters.BlockNumber]",
            "Matrix/SCType[@ID='T1'][@Type='TRotateX']": "270",
        })
        group = self.one(head, "SCType[@ID='FixedRearGroup'][@Type='TMachineNode']")
        self.assert_fields(group, {"Matrix/SCType[@ID='T1'][@Type='TTranslateY']": "10"})
        rear = self.one(group, "SCType[@ID='FixedBack12'][@Type='TFrontDriveMillHolder']")
        self.assert_fields(rear, {
            "ToolNumber": "12", "Matrix/SCType[@ID='T1'][@Type='TRotateX']": "90",
        })

        selector = self.one(root, SELECTOR)
        self.assert_fields(selector, {"ActiveNode": "TestHead"})
        self.assertEqual(self.one(selector, "SCType[@ID='TestHead']").get("Type"), head.get("ID"))

        submachine = self.one(root, SUBMACHINE)
        self.assertEqual(submachine.get("Type"), "SubMachine")
        self.assert_fields(submachine, {
            "ToolNode": group.get("ID"), "WrkNode": "SubSpindle", "Channel": "1",
            "XAxisID": "AxisX1", "YAxisID": "AxisY1", "ZAxisID": "AxisZ2",
            "OriginG54BaseNode": "AxisZ2",
        })
        self.assertEqual(self.one(submachine, "ToolAxisID").get("DefaultValue", ""), "")

    def assert_single_base_image(self, root):
        # Specific to the imaged MM-08 fixture. Other bases may have no image.
        image = self.one(self.one(root, MACHINE), "Schema/ImageFile")
        self.assertTrue(image.get("DefaultValue"))

    def test_duplicate_base_image_despite_intact_head(self):
        root = collection(0, FIXED_HEAD, FIXED_SELECTOR, FIXED_SUBMACHINE.format(tool_axis_attribute=""))
        self.assert_single_base_image(root)
        schema = self.one(self.one(root, MACHINE), "Schema")
        ET.SubElement(schema, "ImageFile", dict(self.one(schema, "ImageFile").attrib))
        self.assert_tool_position(root, 0)
        self.assert_fixed_structure(root)
        with self.assertRaises(AssertionError):
            self.assert_single_base_image(root)

    def test_input_and_explicit_transfer_keep_both_bindings(self):
        for angle in (0, 90):
            for state, tool_axis in (("input", ' DefaultValue=""'), ("transfer", "")):
                with self.subTest(initial_angle=angle, state=state):
                    root = collection(angle, FIXED_HEAD, FIXED_SELECTOR,
                                      FIXED_SUBMACHINE.format(tool_axis_attribute=tool_axis))
                    self.assert_tool_position(root, angle)
                    self.assert_fixed_structure(root)
                    self.assert_single_base_image(root)

    def test_clean_template_keeps_position_and_loses_three_nodes(self):
        for angle in (0, 90):
            with self.subTest(initial_angle=angle):
                root = collection(angle, "", "<Matrix />", "")
                self.assert_tool_position(root, angle)
                self.one(self.one(root, MACHINE), SOCKET)
                for path in (HEAD, SELECTOR, SUBMACHINE):
                    self.assertEqual(root.findall(path), [], path)

    def test_loss_of_each_binding_is_detected_with_position_intact(self):
        submachine = FIXED_SUBMACHINE.format(tool_axis_attribute="")
        for angle in (0, 90):
            for path in (HEAD, SELECTOR, SUBMACHINE):
                with self.subTest(initial_angle=angle, missing=path):
                    root = collection(angle, FIXED_HEAD, FIXED_SELECTOR, submachine)
                    parent_path, _, node_path = path.rpartition("/")
                    parent = self.one(root, parent_path) if parent_path else root
                    parent.remove(self.one(parent, node_path))
                    self.assert_tool_position(root, angle)
                    with self.assertRaises(AssertionError):
                        self.assert_fixed_structure(root)


if __name__ == "__main__":
    unittest.main()
