#requires -Version 7.0
param(
    [string] $MachineMaker = "$env:ProgramData\Sprut Technology\SprutCAM\Version 19\MachineMaker",
    [string] $CamExe = "$env:ProgramFiles\Sprut Technology\SprutCAM 19\Bin64\sc.exe",
    [string] $UnityIndex = "$env:LOCALAPPDATA\MachineModelResearch\full-v19\unity\objects.csv",
    [switch] $Swiss,
    [switch] $SwissRoundTrip,
    [switch] $TryB2Address,
    [switch] $SwissToolBlocks,
    [switch] $SwissHolderPoses,
    [switch] $SwissSocketPairs,
    [switch] $SwissCapacity,
    [string] $SwissPairFolder,
    [switch] $SwissAnglePrecision,
    [switch] $SwissDimensionPrecision,
    [switch] $SwissFixedProbe
)
$ErrorActionPreference = 'Stop'
if ($SwissFixedProbe -and (!$SwissPairFolder -or $SwissDimensionPrecision -or $SwissAnglePrecision)) {
    throw 'The Fixed probe requires a separate folder with synthetic Twin inputs'
}
if ($SwissAnglePrecision -and !$SwissPairFolder) { throw 'Angle precision requires the synthetic Pair folder' }
if ($SwissDimensionPrecision -and (!$SwissPairFolder -or $SwissAnglePrecision)) {
    throw 'Dimension precision requires the synthetic Pair folder and a separate run'
}
if ($SwissSocketPairs) { $SwissHolderPoses = $true }
if ($SwissHolderPoses) {
    if ($SwissToolBlocks -or $SwissCapacity -or $TryB2Address) { throw 'Use -SwissHolderPoses on its own' }
    $SwissRoundTrip = $true
}
if ($TryB2Address -and !$SwissRoundTrip) { throw 'Use -SwissRoundTrip with -TryB2Address' }
& "$PSScriptRoot/Probe-Template.ps1" -MachineMaker $MachineMaker -CamExe $CamExe | Out-Null
if (!('MM19LayoutHost' -as [type])) {
    Add-Type -TypeDefinition @'
using System;
using System.Reflection;
public class MM19LayoutHost : DispatchProxy {
    public static object Assembly;
    public static object LoadSession;
    public static object SaveSession;
    public static object Mechanism;
    protected override object Invoke(MethodInfo method, object[] args) {
        switch (method.Name) {
            case "get_Assembly": return Assembly;
            case "get_LoadSession": return LoadSession;
            case "get_SaveSession": return SaveSession;
            case "get_Mechanism": return Mechanism;
            case "IsLocalizableTableKey": return false;
            case "Generate": return Guid.NewGuid().ToString((bool)args[0] ? "N" : "D");
            case "GetEnglishStringValue": return args[0].ToString();
            default: throw new NotSupportedException(method.Name);
        }
    }
}
'@
}
[IGuidGenerator]::SetInstance([Reflection.DispatchProxy]::Create([IGuidGenerator],[MM19LayoutHost]))
[ILocalizationProvider]::SetInstance([Reflection.DispatchProxy]::Create([ILocalizationProvider],[MM19LayoutHost]))
[MM19LayoutHost]::Assembly = [Assets.Scripts.Model.Assembly.Assembly]::new()
[MM19LayoutHost]::LoadSession = [Assets.Scripts.Model.Assembly.AssemblyDeserializationSession]::new()
[IAssemblyProvider]::SetInstance([Reflection.DispatchProxy]::Create([IAssemblyProvider],[MM19LayoutHost]))
if ($SwissPairFolder) {
    # Private sandbox prepared by verify_swiss_pair_core.py. No triangle placeholders.
    $inputs = Join-Path $SwissPairFolder 'inputs'
    $output = New-Item -ItemType Directory -Path (Join-Path $SwissPairFolder 'schemes')
    $cases = if ($SwissFixedProbe) {
        (0,0),(45.25,12.5)
    } elseif ($SwissDimensionPrecision) {
        (45.25,12.5,-4.5,6.25,-8.75,23.75),(0,90,0,0,0,10),(30,0,-0.1,0.2,0.3,0.1),
        (45,0,0.0009765625,-0.0009765625,0.001953125,0.0009765625),
        (12.5,73.75,89.9990234375,-89.9990234375,30.12345,89.9990234375),
        (0,0,0.001,-0.001,0.000999,0.001),(90,0,123.456789,-2.123456789,17.625,10.123456789),
        (90,90,-123.456,987.654,12.345,23.456),(45,45,1.25,2.5,-3.75,0)
    } elseif ($SwissAnglePrecision) {
        (45,0),(30,0),(0,90),(90,45),(12.5,73.75),(0.1,0),(30.12345,0),(12.345,12.345),
        (0.0009765625,0),(0,0.0009765625),(0.001953125,0),(89.9990234375,0),(12.25,89.9990234375)
    } else {
        (0,0),(45,0),(90,0),(45,45),(90,90)
    }
    $rows = foreach ($case in $cases) {
        $angle, $design, $x, $y, $z, $size = $case
        $dimensions = @{}
        if ($SwissDimensionPrecision) { $dimensions = @{ MeasureCenter = @($x,$y,$z); Thickness = $size } }
        $machine = [Assets.Scripts.Model.Mechanisms.SwissType2FBMachine]::new()
        $machine.ProcessInitNodesAddressables([MM19LayoutHost]::Assembly.Mechanisms)
        $variants = @($machine.GetTemplateTypes() | Where-Object { $_.Item2 -eq 'Type A (X2 - Y)' })
        if ($variants.Count -ne 1 -or !$machine.ChangeKinematicsByTemplateType($variants[0].Item1)) {
            throw 'Expected a unique Swiss Type A (X2 - Y)'
        }
        $folder = New-Item -ItemType Directory -Path (Join-Path $output.FullName "I${angle}_D$design")
        & "$PSScriptRoot/Probe-SwissXml.ps1" -Machine $machine -Folder $folder.FullName `
            -Variant $variants[0].Item2 -Blocks Main -HolderPoses -SocketPairs `
            -Initial $angle -Design $design -PairInputs $inputs -MeasureAngles:$SwissAnglePrecision `
            -ProbeFixed:$SwissFixedProbe @dimensions
    }
    ConvertTo-Json -InputObject @($rows) -Depth 5 | Set-Content -LiteralPath (Join-Path $output.FullName 'poses.json') -Encoding utf8 -NoNewline
    return
}
$texts = @{}
$indexDirectory = Split-Path $UnityIndex
Import-Csv -LiteralPath $UnityIndex | Where-Object { $_.class -eq 'TextAsset' } | ForEach-Object {
    if ($_.text_file -and $_.name) {
        $texts[$_.name] = [IO.File]::ReadAllText((Join-Path $indexDirectory $_.text_file))
    }
}
$template = [Assets.Scripts.Model.Mechanisms.GenericGeometryTemplate]
$template::ClearCache()
$template::TextLoader = [Func[string,string]] { param($name) return $texts[$name] }
$loader = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeDeserializer]
$loader::InternalResourceText = [Func[string,string]] { param($path) return $texts[[IO.Path]::GetFileName($path)] }
try {
    if ($SwissCapacity) { $SwissToolBlocks = $true }
    if ($SwissToolBlocks) { $SwissRoundTrip = $true }
    if ($Swiss -or $SwissRoundTrip) {
        $machine = [Assets.Scripts.Model.Mechanisms.SwissType2FBMachine]::new()
        $machine.ProcessInitNodesAddressables([MM19LayoutHost]::Assembly.Mechanisms)
        if ($SwissRoundTrip) {
            $dest = Join-Path (Split-Path $indexDirectory) ('swiss-' + [guid]::NewGuid().ToString('N'))
            [void][IO.Directory]::CreateDirectory($dest)
            $fixture = & "$PSScriptRoot/Probe-MachineCore.ps1" -MachineMaker $MachineMaker
        }
        foreach ($variant in $machine.GetTemplateTypes()) {
            if ($SwissHolderPoses) {
                if ($variant.Item2 -ne 'Type A (X2 - Y)') { continue }
                $cases = if ($SwissSocketPairs) {
                    (0,0,10), (45,0,10), (45,45,10), (0,0,23.75)
                } else {
                    (0,0,10), (45,0,10), (90,0,10), (45,45,10), (90,90,10)
                }
                foreach ($case in $cases) {
                    $initial, $design, $thickness = $case
                    $test = [Assets.Scripts.Model.Mechanisms.SwissType2FBMachine]::new()
                    $test.ProcessInitNodesAddressables([MM19LayoutHost]::Assembly.Mechanisms)
                    if (!$test.ChangeKinematicsByTemplateType($variant.Item1)) { throw "Cannot apply $($variant.Item1)" }
                    & "$PSScriptRoot/Probe-SwissXml.ps1" -Machine $test -Folder $dest -Variant $variant.Item2 -Triangle (Join-Path $fixture.Directory 'triangle.osd') -Blocks Main -HolderPoses -Initial $initial -Design $design -SocketPairs:$SwissSocketPairs -Thickness $thickness
                }
                return
            }
            if ($SwissToolBlocks) {
                $modes = if ($SwissCapacity) { 'AtLimit','OverLimit' } else { 'Main','Sub','Both' }
                foreach ($mode in $modes) {
                    $test = [Assets.Scripts.Model.Mechanisms.SwissType2FBMachine]::new()
                    $test.ProcessInitNodesAddressables([MM19LayoutHost]::Assembly.Mechanisms)
                    if (!$test.ChangeKinematicsByTemplateType($variant.Item1)) { throw "Cannot apply $($variant.Item1)" }
                    & "$PSScriptRoot/Probe-SwissXml.ps1" -Machine $test -Folder $dest -Variant $variant.Item2 -Triangle (Join-Path $fixture.Directory 'triangle.osd') -Blocks $mode
                }
                continue
            }
            if (!$machine.ChangeKinematicsByTemplateType($variant.Item1)) { throw "Cannot apply $($variant.Item1)" }
            if ($SwissRoundTrip) {
                & "$PSScriptRoot/Probe-SwissXml.ps1" -Machine $machine -Folder $dest -Variant $variant.Item2 -Triangle (Join-Path $fixture.Directory 'triangle.osd') -RenameB:$TryB2Address
                continue
            }
            foreach ($node in $machine.Nodes) {
                if (!$node.GetIncomingMovableConnection()) { continue }
                $parent = $node.GetIncomingConnectionPlace($true).Connection.Parent.Owner
                [pscustomobject]@{
                    Template = $variant.Item2
                    Axis = $node.AxisParameters.Address
                    Parent = $parent.Name
                    ParentAddress = $parent.AxisParameters.Address
                    Control = $node.AxisParameters.Control
                }
            }
        }
        if ($SwissHolderPoses) { throw 'Type A (X2 - Y) not found' }
        return
    }
    $layouts = [Assets.Scripts.Model.Mechanisms.GenericMillingGeometry]::SupportedTemplates
    foreach ($id in $layouts) {
        $machine = [Assets.Scripts.Model.Mechanisms.MillingMachine]::new()
        $machine.EnableGeneric()
        if (!$machine.ChangeKinematicsByTemplateType($id)) { throw "Cannot create kinematics for $id" }
        $layout = $template::LoadLayout($id)
        $parts = $template::Generate($machine, $id)
        if ($parts.Count -ne $layout.Parts.Count) { throw "Part count mismatch for $id" }
        $bytesWritten = 0
        $snapCount = 0
        $lineCount = 0
        foreach ($part in $parts) {
            if (!$part.Node -or !$part.Geometry -or !$part.Geometry.Vertices.Count) { throw "Empty part $($part.Id) in $id" }
            $mesh = [Assets.Scripts.Model.VisualModels.RenderMeshData]::FromGenerated($part.Geometry, $true)
            $bytes = [Assets.Scripts.Model.OSD.OSDWriter]::CreateOSDBytes(
                $mesh, $part.Color, $part.Geometry.Matrix, $part.Geometry.SnapObjects)
            if ($bytes.Length -le 105) { throw "Empty OSD for $id/$($part.Id)" }
            $read = [Assets.Scripts.Model.OSD.OSDReader]::Read($bytes, [Threading.CancellationToken]::None).GetAwaiter().GetResult()
            if ($read.OGLVersion -ne 2 -or !$read.Vertices.Count -or !$read.GroupedIndicesByColor.Count -or
                $read.SnapObjects.Count -ne $part.Geometry.SnapObjects.Count) {
                throw "OSD round trip failed for $id/$($part.Id)"
            }
            $bytesWritten += $bytes.Length
            $snapCount += $read.SnapObjects.Count
            $lineCount += $read.Lines.Count
        }
        [pscustomobject]@{
            Template = $id
            Nodes = $machine.Nodes.Count
            Parts = $parts.Count
            Vertices = ($parts | ForEach-Object { $_.Geometry.Vertices.Count } | Measure-Object -Sum).Sum
            OSDBytes = $bytesWritten
            Snaps = $snapCount
            Lines = $lineCount
        }
    }
} finally {
    $template::TextLoader = $null
    $loader::InternalResourceText = $null
    $template::ClearCache()
}
