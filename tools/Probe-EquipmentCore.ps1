#requires -Version 7.0
param(
    [Parameter(Mandatory)] [string] $MachineMaker,
    [Parameter(Mandatory)] [ValidateSet('Selector', 'Registered')] [string] $Route,
    [Parameter(Mandatory)] [string] $Folder,
    [ValidateSet('Matching', 'Absent', 'Different')] [string] $BaseMatrix = 'Matching'
)

$ErrorActionPreference = 'Stop'
$folderPath = (Get-Item -LiteralPath $Folder).FullName
if (![IO.Directory]::Exists($folderPath)) {
    throw 'Folder must be an existing private directory'
}

$document = [Xml.XmlDocument]::new()
$document.LoadXml((& "$PSScriptRoot/New-EquipmentTree.ps1"))
$connector = $document.SelectSingleNode("//SCType[@ID='ConnectorBlock1']")
$case = $connector.SelectSingleNode("SCType[@ID='RotaryTableSelector']")
$basePose = $case.SelectSingleNode("SCType[@ID='BaseMachineEquipment2']/Matrix")
if ($BaseMatrix -eq 'Absent') {
    [void]$basePose.ParentNode.RemoveChild($basePose)
} elseif ($BaseMatrix -eq 'Different') {
    $basePose.SelectSingleNode('SCType/Translation/X').SetAttribute('DefaultValue', '17')
}
if ($Route -eq 'Registered') {
    $connector.RemoveAttribute('IsMechanismSelectorConnector')
    $connector.RemoveAttribute('IsChuckConnectorNode')
    [void]$document.DocumentElement.AppendChild($case)
    $reference = $document.CreateElement('SCType')
    $reference.SetAttribute('ID', 'RotaryTableSelectorReference')
    $reference.SetAttribute('Type', $case.GetAttribute('ID'))
    [void]$connector.AppendChild($reference)
}

foreach ($name in 'MachineCore.Math', 'MachineCore', 'Newtonsoft.Json') {
    [void][Reflection.Assembly]::LoadFrom((Join-Path $MachineMaker "MachineMaker_Data/Managed/$name.dll"))
}

Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Reflection;

public class MM19EquipmentProbeHost : DispatchProxy {
    public static object Assembly;
    public static object LoadSession;
    public static readonly List<string> Errors = new List<string>();
    public static Func<string> BrandMappingSource = () => {
        const string fields = "<Field Id=\"Rx\"/><Field Id=\"Ry\"/><Field Id=\"Rz\"/><Field Id=\"Rw\"/>";
        return "<Brands ParseFallback=\"Unknown\"><Brand Name=\"Unknown\">" + fields +
            "</Brand><Default Name=\"Unknown\">" + fields + "</Default></Brands>";
    };

    protected override object Invoke(MethodInfo method, object[] args) {
        switch (method.Name) {
            case "get_Assembly": return Assembly;
            case "get_LoadSession": return LoadSession;
            case "IsLocalizableTableKey": return false;
            case "Generate": return Guid.NewGuid().ToString((bool)args[0] ? "N" : "D");
            case "GetEnglishStringValue": return args[0].ToString();
            case "Message": return null;
            case "Warning": Console.Error.WriteLine(args[0]); return null;
            case "Error":
                Errors.Add(Convert.ToString(args[0]));
                Console.Error.WriteLine(args[0]);
                return null;
            default: throw new NotSupportedException(method.Name);
        }
    }
}
'@

$proxy = [MM19EquipmentProbeHost]
[MachineCore.Helpers.Transformations.TcpTransforms]::BrandMappingSource = $proxy::BrandMappingSource
[ILogger]::SetInstance([Reflection.DispatchProxy]::Create([ILogger], $proxy))
[IGuidGenerator]::SetInstance([Reflection.DispatchProxy]::Create([IGuidGenerator], $proxy))
[ILocalizationProvider]::SetInstance([Reflection.DispatchProxy]::Create([ILocalizationProvider], $proxy))
$assembly = [Assets.Scripts.Model.Assembly.Assembly]::new()
$session = [Assets.Scripts.Model.Assembly.AssemblyDeserializationSession]::new()
$proxy::Assembly = $assembly
$proxy::LoadSession = $session
[IAssemblyProvider]::SetInstance([Reflection.DispatchProxy]::Create([IAssemblyProvider], $proxy))
$mode = [Assets.Scripts.Model.Assembly.Assembly+AssemblyMode]::MillingMachineBuilding
if (!$assembly.ChangeMode($mode, $false).GetAwaiter().GetResult()) {
    throw "Cannot initialize the probe in $mode"
}

$deserializer = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeDeserializer]
$converter = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeDataConverter]
$items = $deserializer::LoadSCCollectionItemsFromPath($document, $false)
# The session uses the nominal path to derive its scheme folder. The XML stays in memory.
$nominalPath = Join-Path $folderPath 'SyntheticEquipment.xml'
$session.SetSCCollectionItems($items, $nominalPath)
$mechanisms = $converter::LoadMechanismFromXML($session.Schema, $folderPath, $true).GetAwaiter().GetResult()
if ($proxy::Errors.Count) {
    throw "MachineCore reported errors while loading the synthetic equipment"
}

$mills = @($mechanisms | Where-Object { $_ -is [Assets.Scripts.Model.Mechanisms.MillingMachine] })
$equipment = @($mechanisms | Where-Object { $_ -is [Assets.Scripts.Model.Mechanisms.MachineEquipment] })
if ($mills.Count -ne 1 -or $equipment.Count -ne 1) {
    throw "Expected one milling machine and one equipment mechanism, found $($mills.Count) and $($equipment.Count)"
}
$mill = $mills[0]
$table = $equipment[0]
$incoming = $table.IncomingBaseConnectionPlace
$seat = $incoming.Connection.Parent
$parameter = [Assets.Scripts.Model.Connectors.ConnectionPlaceParameterName]::ConnectorSCTypeId
if ($incoming.Connection -isnot [Assets.Scripts.Model.Connectors.FixedConnection] -or
    !$seat -or $seat.GetParameterValue($parameter).Value -ne 'ConnectorBlock1' -or
    $seat.IsMechanismSelectorConnector() -ne ($Route -eq 'Selector') -or !$table.State) {
    throw "Expected an active equipment mechanism attached at ConnectorBlock1 via $Route"
}

$nodeParameter = [Assets.Scripts.Model.NodeParameterName]::NodeSCTypeId
$axes = @($table.Nodes | Where-Object { $_.GetParameterValue($nodeParameter).Value -eq 'AxisA1' })
$outputs = @($table.WorkpieceConnectors | Where-Object { $_.GetParameterValue($parameter).Value -eq 'Workpiece' })
if ($axes.Count -ne 1 -or $outputs.Count -ne 1 -or
    ![object]::ReferenceEquals($axes[0], $outputs[0].Owner)) {
    throw 'Expected one AxisA1 and its Workpiece connector'
}
$axis = $axes[0]
$output = $outputs[0]

function ConvertTo-MatrixElements($Matrix) {
    for ($row = 0; $row -lt 4; $row++) {
        for ($column = 0; $column -lt 4; $column++) {
            [double]$Matrix[$row, $column]
        }
    }
}

# Store the column-vector transform as 16 numbers in row-major order.
$result = [ordered]@{
    route = $Route
    matrix_variant = $BaseMatrix
    seat_world = @(ConvertTo-MatrixElements $seat.WorldD)
    base_local = @(ConvertTo-MatrixElements $table.BaseNode.Location.MatrixD)
    base_world = @(ConvertTo-MatrixElements $table.BaseNode.WorldD)
    axis_local = @(ConvertTo-MatrixElements $axis.Location.MatrixD)
    axis_world = @(ConvertTo-MatrixElements $axis.WorldD)
    output_local = @(ConvertTo-MatrixElements $output.Location.MatrixD)
    output_world = @(ConvertTo-MatrixElements $output.WorldD)
    seat_id = $seat.GetParameterValue($parameter).Value
    seat_is_selector = $seat.IsMechanismSelectorConnector()
    equipment_state = $table.State
}
$mainWorkpieces = @($mill.WorkpieceConnectors | Where-Object { $_.GetParameterValue($parameter).Value -eq 'Workpiece0' })
if ($mainWorkpieces.Count -gt 1) {
    throw 'Expected at most one main Workpiece0 connector'
}
if ($mainWorkpieces.Count -eq 1) {
    $result.table_world = @(ConvertTo-MatrixElements $mainWorkpieces[0].WorldD)
}
[Console]::Out.WriteLine((ConvertTo-Json -InputObject $result -Depth 4 -Compress))
