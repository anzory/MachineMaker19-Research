"""Check the serialized MM-08 neighbors in minimal synthetic XML fragments.

The samples declare empty ODTurnTools and MainAxialTools elements in a
SwissLathe2ChannelTemplate. The template supplies the resolved selectors.
"""

import re
import unittest
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation


X1_PATH = "Schema/AxisY1/AxisX1"
TURN_GROUP = "ODTools/ODTurnToolsBlock/ODTurnTools"
AXIAL_GROUP = "AxisB/AxialBlock/AxialBlockNode/MainAxialTools"
B_STATE = "MachineStateParameters/AxisBPos"


def _one_element(root, path):
    matches = root.findall(path)
    if len(matches) != 1:
        raise ValueError(f"{path} requires one element, found {len(matches)}")
    return matches[0]


def _check_defaults(root, path, **expected):
    for field, value in expected.items():
        field_path = f"{path}/{field}"
        actual = _one_element(root, field_path).get("DefaultValue")
        if actual is not None and isinstance(value, Decimal):
            try:
                actual = Decimal(actual)
            except InvalidOperation:
                pass
        if actual != value:
            raise ValueError(f"{field_path} expected {value}, got {actual!r}")


def check_neighbor_bindings(collection, initial_angle):
    """Raise ValueError if the serialized fields differ from the MM-08 case."""
    if collection.tag != "SCCollection":
        raise ValueError("Expected an SCCollection root")
    machine = _one_element(collection, "SCType[@Type='SwissLathe2ChannelTemplate']")

    _check_defaults(
        machine, "MachineDimensions/BAxis", Enabled="True",
        CenterX=Decimal("12.5"), CenterY=Decimal("-25.25"), CenterZ=Decimal("37.75"),
    )
    _check_defaults(
        machine, B_STATE, AxisControl="Manual",
        Min=Decimal(0), Max=Decimal(90), InitialValue=Decimal(initial_angle),
    )
    b_state = _one_element(machine, B_STATE)
    # MM-08 documents a project angle of zero when DesignTimeValue is omitted.
    if b_state.find("DesignTimeValue") is not None:
        _check_defaults(machine, B_STATE, DesignTimeValue=Decimal(0))

    for group, number, point in (
        ("LatheTools", 7, (9, 4, -7)),
        ("AxialTools", 11, (8, -5, -6)),
    ):
        group_path = f"MachineDimensions/{group}"
        _check_defaults(
            machine, group_path, OffsetX=Decimal(0), OffsetY=Decimal(0),
            OffsetZ=Decimal(0), Step=Decimal(0),
        )
        x, y, z = point
        _check_defaults(
            machine, f"{group_path}/Tool1", Enabled="True",
            N=Decimal(number), X=Decimal(x), Y=Decimal(y), Z=Decimal(z),
        )
        for slot in range(2, 10):
            _check_defaults(machine, f"{group_path}/Tool{slot}", Enabled="False")
    _check_defaults(
        machine, "MachineDimensions/AxialTools", StepY=Decimal(0), Thickness=Decimal(10),
    )

    x1 = _one_element(machine, X1_PATH)
    _one_element(x1, "AxisB")
    for path in (TURN_GROUP, AXIAL_GROUP):
        group = _one_element(x1, path)
        if group.attrib or len(group):
            raise ValueError(f"{path} expected an empty inherited group")


def _synthetic_collection(initial_angle):
    disabled_slots = "".join(
        f'<Tool{slot}><Enabled DefaultValue="False" /></Tool{slot}>'
        for slot in range(2, 10)
    )
    group_offsets = """
        <OffsetX DefaultValue="0" /><OffsetY DefaultValue="0" />
        <OffsetZ DefaultValue="0" /><Step DefaultValue="0" />
    """
    return ET.fromstring(f"""
        <SCCollection>
          <SCType ID="NeighborFixture" Type="SwissLathe2ChannelTemplate">
            <MachineDimensions>
              <BAxis>
                <Enabled DefaultValue="True" />
                <CenterX DefaultValue="12.5" /><CenterY DefaultValue="-25.25" />
                <CenterZ DefaultValue="37.75" />
              </BAxis>
              <LatheTools>
                {group_offsets}
                <Tool1>
                  <Enabled DefaultValue="True" /><N DefaultValue="7" />
                  <X DefaultValue="9" /><Y DefaultValue="4" /><Z DefaultValue="-7" />
                </Tool1>
                {disabled_slots}
              </LatheTools>
              <AxialTools>
                {group_offsets}
                <StepY DefaultValue="0" /><Thickness DefaultValue="10" />
                <Tool1>
                  <Enabled DefaultValue="True" /><N DefaultValue="11" />
                  <X DefaultValue="8" /><Y DefaultValue="-5" /><Z DefaultValue="-6" />
                </Tool1>
                {disabled_slots}
              </AxialTools>
            </MachineDimensions>
            <MachineStateParameters>
              <AxisBPos>
                <AxisControl DefaultValue="Manual" /><Min DefaultValue="0" />
                <Max DefaultValue="90" /><InitialValue DefaultValue="{initial_angle}" />
              </AxisBPos>
            </MachineStateParameters>
            <Schema><AxisY1><AxisX1>
              <ODTools><ODTurnToolsBlock><ODTurnTools /></ODTurnToolsBlock></ODTools>
              <AxisB><AxialBlock><AxialBlockNode><MainAxialTools /></AxialBlockNode></AxialBlock></AxisB>
            </AxisX1></AxisY1></Schema>
          </SCType>
        </SCCollection>
    """)


class SwissNeighborBindingsTests(unittest.TestCase):
    def test_both_initial_angles_with_default_or_explicit_design_zero(self):
        for angle in (0, 90):
            with self.subTest(angle=angle):
                collection = _synthetic_collection(angle)
                check_neighbor_bindings(collection, angle)
                b_state = collection.find(f"SCType/{B_STATE}")
                ET.SubElement(b_state, "DesignTimeValue", DefaultValue="0")
                check_neighbor_bindings(collection, angle)

    def test_rejects_changed_settings_or_tool_data(self):
        cases = (
            (f"{B_STATE}/AxisControl", "NC"),
            (f"{B_STATE}/InitialValue", "45"),
            (f"{B_STATE}/Max", "45"),
            ("MachineDimensions/BAxis/CenterY", "0"),
            ("MachineDimensions/LatheTools/Tool1/X", "8"),
            ("MachineDimensions/LatheTools/Tool1/N", "11"),
            ("MachineDimensions/AxialTools/Tool1/Enabled", "False"),
            ("MachineDimensions/AxialTools/Tool1/Z", "0"),
            ("MachineDimensions/AxialTools/Tool2/Enabled", "True"),
            ("MachineDimensions/AxialTools/Thickness", "0"),
        )
        for path, value in cases:
            with self.subTest(path=path):
                collection = _synthetic_collection(90)
                collection.find(f"SCType/{path}").set("DefaultValue", value)
                with self.assertRaisesRegex(ValueError, re.escape(path)):
                    check_neighbor_bindings(collection, 90)

    def test_rejects_nonzero_design_angle(self):
        collection = _synthetic_collection(90)
        b_state = collection.find(f"SCType/{B_STATE}")
        ET.SubElement(b_state, "DesignTimeValue", DefaultValue="45")
        with self.assertRaisesRegex(ValueError, "DesignTimeValue"):
            check_neighbor_bindings(collection, 90)

    def test_rejects_swapping_the_branches_across_b(self):
        collection = _synthetic_collection(0)
        x1 = collection.find(f"SCType/{X1_PATH}")
        b_axis = x1.find("AxisB")
        od_tools = x1.find("ODTools")
        axial_block = b_axis.find("AxialBlock")
        x1.remove(od_tools)
        b_axis.remove(axial_block)
        b_axis.append(od_tools)
        x1.append(axial_block)
        with self.assertRaisesRegex(ValueError, re.escape(TURN_GROUP)):
            check_neighbor_bindings(collection, 0)
        b_axis.remove(od_tools)
        x1.append(od_tools)
        with self.assertRaisesRegex(ValueError, re.escape(AXIAL_GROUP)):
            check_neighbor_bindings(collection, 0)

    def test_rejects_override_inside_an_inherited_group(self):
        collection = _synthetic_collection(0)
        group = collection.find(f"SCType/{X1_PATH}/{AXIAL_GROUP}")
        ET.SubElement(group, "MainAxialSocket1")
        with self.assertRaisesRegex(ValueError, re.escape(AXIAL_GROUP)):
            check_neighbor_bindings(collection, 0)


if __name__ == "__main__":
    unittest.main()
