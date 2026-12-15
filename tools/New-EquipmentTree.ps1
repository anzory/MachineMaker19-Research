# Keep the equipment pose identical in the two representations read by MachineCore.
$equipmentX = -40
$equipmentY = -410
$equipmentZ = -567

@"
<?xml version="1.0" encoding="utf-8"?>
<SCCollection ID="">
  <SCType ID="TestMill" Type="AbstractMachine" Caption="Synthetic milling machine">
    <MachineStateParameters>
      <SCType ID="AxisXPos" Type="TAxisXPosition">
        <Address DefaultValue="X" />
      </SCType>
      <SCType ID="AxisYPos" Type="TAxisYPosition">
        <Address DefaultValue="Y" />
      </SCType>
      <SCType ID="AxisAPos" Type="ComplexType">
        <Address DefaultValue="A" />
      </SCType>
    </MachineStateParameters>
    <Schema Caption="Synthetic milling machine">
      <SCType ID="MechanismType" Type="String" DefaultValue="MillingMachine" />
      <SCType ID="MechanismGuid" Type="String" DefaultValue="45fdeaca-71e2-49c5-9c8b-31c6c2466319" />
      <SCType ID="AxisY" Type="TToolAxisY" Caption="Y">
        <SCType ID="AxisX" Type="TToolAxisX" Caption="X">
          <SCType ID="SimpleWorkpieceWrapper0" Type="TMachineNode">
            <Matrix>
              <SCType ID="ShiftX" Type="TTranslateX" DefaultValue="-580" />
              <SCType ID="ShiftY" Type="TTranslateY" DefaultValue="-310" />
              <SCType ID="ShiftZ" Type="TTranslateZ" DefaultValue="-777" />
            </Matrix>
            <SCType ID="Workpiece0" Type="TWorkpieceHolderNode" Caption="Workpiece" />
          </SCType>
          <SCType ID="ConnectorBlock1" Type="TMachineNode" IsMechanismSelectorConnector="True">
            <Matrix>
              <SCType ID="ShiftX" Type="TTranslateX" DefaultValue="-100" />
              <SCType ID="ShiftY" Type="TTranslateY" DefaultValue="100" />
            </Matrix>
            <SCType ID="RotaryTableSelector" Type="TCaseNode">
              <ActiveNode DefaultValue="BaseMachineEquipment2" />
              <SCType ID="BaseMachineEquipment2" Type="TMachineEquipmentBaseNode" Caption="Synthetic rotary table">
                <SCType ID="MechanismType" Type="String" DefaultValue="MachineEquipment" />
                <SCType ID="MechanismGuid" Type="String" DefaultValue="cd8607a1-de10-44b6-977f-43bdbae872c0" />
                <TransformData>
                  <X DefaultValue="$equipmentX" />
                  <Y DefaultValue="$equipmentY" />
                  <Z DefaultValue="$equipmentZ" />
                  <Rx DefaultValue="0" />
                  <Ry DefaultValue="0" />
                  <Rz DefaultValue="0" />
                </TransformData>
                <Matrix>
                  <SCType ID="EquipmentPose" Type="TComplexTransformation3d">
                    <Translation>
                      <X DefaultValue="$equipmentX" />
                      <Y DefaultValue="$equipmentY" />
                      <Z DefaultValue="$equipmentZ" />
                    </Translation>
                    <Rotation>
                      <Convention DefaultValue="EulerXYZ" />
                      <R1 DefaultValue="0" />
                      <R2 DefaultValue="0" />
                      <R3 DefaultValue="0" />
                    </Rotation>
                  </SCType>
                </Matrix>
                <SCType ID="AxisA1" Type="TMachineAxis" Caption="A">
                  <AxisType DefaultValue="Rotary" />
                  <ParameterName DefaultValue="AxisAPos" />
                  <Scale DefaultValue="-1" />
                  <Matrix>
                    <SCType ID="AxisRotation" Type="TRotateY" DefaultValue="-90" />
                  </Matrix>
                  <SCType ID="SimpleWorkpieceWrapper" Type="TMachineNode">
                    <Matrix>
                      <SCType ID="FaceRotation" Type="TRotateY" DefaultValue="-270" />
                    </Matrix>
                    <SCType ID="Workpiece" Type="TWorkpieceHolderNode" Caption="Workpiece" />
                  </SCType>
                </SCType>
              </SCType>
            </SCType>
          </SCType>
        </SCType>
      </SCType>
    </Schema>
  </SCType>
</SCCollection>
"@
