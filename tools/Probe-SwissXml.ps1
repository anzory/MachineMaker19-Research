#requires -Version 7.0
# Invoked by Probe-GenericLayouts.ps1 -SwissRoundTrip after setting up the host.
param($Machine, [string] $Folder, [string] $Variant, [string] $Triangle, [switch]$RenameB, [string] $Blocks,
      [switch] $HolderPoses, [double] $Initial, [double] $Design, [switch] $SocketPairs, [double] $Thickness = 10,
      [string] $PairInputs, [switch] $MeasureAngles, [double[]] $MeasureCenter, [switch] $ProbeFixed,
      [switch] $ImageStages, [switch] $HolderStages, [ValidateRange(0,2)] [int] $HolderProfile,
      $SpindleBuild, [switch] $AllNodes)
$ErrorActionPreference = 'Stop'
$imageRoles = @('X1','B')
if ($SpindleBuild) {
    if (!$PairInputs -or !$HolderPoses -or !$SocketPairs -or $Blocks -ne 'Main' -or
        $ProbeFixed -or $RenameB -or $Variant -cne 'Type A (X2 - Y)') { throw 'Unexpected spindle setup' }
    $links = @{ X1='AxisY1/AxisX1'; B='AxisY1/AxisX1/AxisB'; C1='AxisZ1/AxisC1'; C2='AxisX2/AxisZ2/AxisC2' }
    if ($AllNodes) {
        $links += @{ Base='.'; Y1='AxisY1'; Y2='AxisY2'; X2='AxisX2'; Z1='AxisZ1'; Z2='AxisX2/AxisZ2' }
    }
    $imageRoles = @($links.Keys)
} elseif ($AllNodes) {
    throw 'AllNodes requires the spindle probe'
}
if ($MeasureAngles -and (!$PairInputs -or !$HolderPoses)) { throw 'Expected a Pair angle probe' }
if ($MeasureCenter -and (!$PairInputs -or !$HolderPoses -or !$SocketPairs -or $MeasureCenter.Length -ne 3)) {
    throw 'Expected three coordinates for the Pair dimension probe'
}
$measureHolderPositions = $PSBoundParameters.ContainsKey('HolderProfile')
if ($measureHolderPositions -and (!$HolderStages -or !$MeasureCenter -or !$PairInputs -or
    !$HolderPoses -or !$SocketPairs -or $Blocks -ne 'Main' -or $MeasureAngles -or $ProbeFixed)) {
    throw 'A holder profile requires a separate Pair facet probe with holder stages'
}
$save = [Assets.Scripts.Model.Assembly.AssemblySerializationSession]::new()
$load = [Assets.Scripts.Model.Assembly.AssemblyDeserializationSession]::new()
[MM19LayoutHost]::SaveSession = $save
[MM19LayoutHost]::LoadSession = $load
[MM19LayoutHost]::Mechanism = $Machine
$presenter = [Reflection.DispatchProxy]::Create([IMechanismPresenter],[MM19LayoutHost])
$reader = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeDeserializer]
$writer = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeSerializer]
$swissData = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeData.SwissTypeMachineData]
$id = 'TestSwiss' + [IO.Directory]::GetFiles($Folder,'*.xml').Length
if ($HolderPoses) { $id = "Swiss_I${Initial}_D${Design}" }
if ($SocketPairs) {
    $Machine.AxialToolsThickness = $Thickness
    if ($Thickness -eq 23.75) { $id += '_T2375' }
}
$path = Join-Path $Folder "$id.xml"
$save.Start()
$save.SetSchemeMainFolder($Folder)
$collection = $reader::LoadInheritedFromSwissType2FBMachine($id)
$save.SetMachineCollection($collection)
$ext = [Assets.Scripts.Model.MachineScheme.SCTypeExtensions]
if ($SocketPairs) {
    # Give each test machine its own library identity before serialization.
    $guid = [guid]::NewGuid().ToString('B')
    $collection.Caption = $id
    [void]$ext::SetValueToFoundChildId($collection, 'GUID', $guid)
    [void]$ext::SetValueToFoundChildId($collection, 'Name', $id)
}
$schema = $ext::GetChildByType($collection,"Schema")
if (!$schema) { $schema = $ext::GetChildById($collection,"Schema") }
$ext::MakeObjectByType($schema,$collection.XMLObjectType)
$schema.Parent = $collection
$axis = $Machine.GetNodeByNodeType([Assets.Scripts.Model.Mechanisms.SwissTypeMachine+STM_NodeType]::B)
$axis.AxisParameters.Control = 'Manual'
if ($RenameB) { $axis.AxisParameters.Address = 'B2' }
$center = [MachineCore.Mathematics.Vector3D]::new(12.5,-25.25,37.75)
if ($MeasureCenter) {
    $center = [MachineCore.Mathematics.Vector3D]::new($MeasureCenter[0],$MeasureCenter[1],$MeasureCenter[2])
}
$axis.Location.SetPosition([ref]$center)
if ($MeasureCenter) {
    $assignedPosition = $axis.Location.Value.Position
    $assignedDimensions = @($assignedPosition.X,$assignedPosition.Y,$assignedPosition.Z,$Machine.AxialToolsThickness)
}
$conn = $axis.GetIncomingMovableConnection()
$conn.Min = 0
$conn.Max = 90
if ($HolderPoses) {
    $conn.Home = $Initial
    $conn.DesignTimeValue = $Design
    if ($MeasureAngles) {
        $assignedAngles = @([double]$conn.Home, [double]$conn.DesignTimeValue)
        $angleTypes = @($conn.Home.GetType().FullName, $conn.DesignTimeValue.GetType().FullName)
    }
}
if ($Blocks) {
    if ($measureHolderPositions) {
        $holderPositions = switch ($HolderProfile) {
            0 { @{ 7 = @(4.25,-5.5,6.75); 11 = @(-7.125,8.25,-9.5) } }
            1 { @{ 7 = @(0.1,-0.2,0.3); 11 = @(0,0,0) } }
            2 { @{ 7 = @(0.0009765625,-0.0009765625,0.001953125); 11 = @(89.9990234375,0.1,-89.9990234375) } }
        }
    }
    function Add-ProbeHolder($block, [int]$number) {
        $block.Enabled = $true
        $holder = [Assets.Scripts.Model.MachineNodeType.ToolHolderNode]::new($Machine)
        $holder.Name = "Test$number"
        $holder.N = $number
        [void]$holder.ConnectToNode($block, 'Fixed')
        $x, $y, $z = if ($measureHolderPositions) { $holderPositions[$number] } else { 1,2,3 }
        $point = [MachineCore.Mathematics.Vector3D]::new($x,$y,$z)
        $holder.Location.SetPosition([ref]$point)
    }
    if ($Blocks -in 'AtLimit','OverLimit') {
        $extra = [int]($Blocks -eq 'OverLimit')
        $Machine.AxialToolsThickness = 23.75
        foreach ($i in 1..(9 + $extra)) {
            Add-ProbeHolder $Machine.X1TurnBlockNode $i
            Add-ProbeHolder $Machine.BTools1BlockNode (10 + $i)
        }
    } else {
        Add-ProbeHolder $Machine.X1TurnBlockNode 7
        if ($Blocks -ne 'Sub') { Add-ProbeHolder $Machine.BTools1BlockNode 11 }
        if ($Blocks -ne 'Main') { Add-ProbeHolder $Machine.BTools2BlockNode 22 }
    }
}
$images = Join-Path $Folder 'Images'
[void][IO.Directory]::CreateDirectory($images)
if ($ProbeFixed) {
    if (!$PairInputs -or !$HolderPoses -or !$SocketPairs) { throw 'Expected the synthetic Twin probe' }
    $templateNodes = $Machine.Nodes.Count
    $fixedChildren = foreach ($parent in $axis.GetParent(),$axis) {
        $role = [string]$Machine.GetNodeTypeByNode($parent)
        foreach ($index in 1,2) {
            $name = "${role}_$index"
            $child = $Machine.AddNode($name, $parent, 'Fixed')
            if ($child.GetParent() -ne $parent -or $child.GetIncomingConnectionType() -ne 'Fixed') {
                throw "Invalid child $name"
            }
            $child
        }
    }
}
foreach ($node in $Machine.Nodes) {
    if ($PairInputs) {
        $role = [string]$Machine.GetNodeTypeByNode($node)
        if ($ProbeFixed) {
            if ($node -notin $fixedChildren) { continue }
            $name = "$($node.Name).osd"
        } else {
            if ($role -notin $imageRoles) { continue }
            $name = if ($role -ceq 'Base') { 'Base.osd' } else { "Axis$role.osd" }
        }
        $target = Join-Path $images $name
        [IO.File]::Copy((Join-Path $PairInputs $name),$target,$false)
        $local = [Assets.Scripts.Model.OSD.OSDReader]::GetMatrixFromOSD($target)
        $node.VisualModel.FileName = $target
        $node.VisualModel.Location.SetMatrixD([ref]$local)
        continue
    }
    $target = Join-Path $images ($id + '_' + $Machine.GetNodeTypeByNode($node) + '.osd')
    [IO.File]::Copy($Triangle,$target)
    $node.VisualModel.FileName = $target
}
if ($ImageStages) {
    function Get-SwissImageHashes {
        $hashes = @{}
        foreach ($parent in 'AxisX1','AxisB') {
            $file = Join-Path $images "$parent.osd"
            $hashes[$parent] = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant()
        }
        return $hashes
    }
    $stages = [ordered]@{ Before = Get-SwissImageHashes }
}
if ($HolderStages) {
    $holderReader = Join-Path $PSScriptRoot 'Read-SwissHolderState.ps1'
    $holderStates = [ordered]@{ Before = & $holderReader -Machine $Machine }
}
[void]$swissData::SaveSwiss2FBMachine($schema, $presenter)
if ($SpindleBuild) {
    $metadata = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeData.MachineMakerData]
    $metadata::SetMachineMakerData($collection,$SpindleBuild.bundleVersion,$SpindleBuild.isNightBuildVersion)
}
if ($HolderStages) { $holderStates.AfterMachine = & $holderReader -Machine $Machine }
if ($ImageStages) { $stages.AfterMachine = Get-SwissImageHashes }
if (!$writer::SaveToPath($save.GetResultSCCollection(), $path)) { throw "Save failed for $path" }
if ($ImageStages) { $stages.AfterPath = Get-SwissImageHashes }
$doc = [xml][IO.File]::ReadAllText($path)
if (!$writer::CheckSchemeContentHash($doc)) { throw "Invalid hash in $path" }
if ($SpindleBuild) {
    $profile = $doc.SelectSingleNode("/SCCollection/SCType[@Type='SwissLathe2ChannelTemplate' and @ID='$id']")
    if ($profile.GUID.DefaultValue -cne $guid -or $doc.SelectNodes('//ImageFile').Count -ne $links.Count -or
        $profile.SelectSingleNode("SCType[@ID='MachineMakerVersion']").DefaultValue -cne $SpindleBuild.bundleVersion) {
        throw 'Unexpected spindle XML'
    }
    $xmlPoses = @{}
    foreach ($key in $links.Keys) {
        $element = $profile.SelectSingleNode("Schema/$($links[$key])")
        $name = if ($key -ceq 'Base') { 'Base.osd' } else { "Axis$key.osd" }
        if ($null -eq $element -or $element.SelectNodes('ImageFile').Count -ne 1 -or
            $element.SelectSingleNode('ImageFile').DefaultValue -cne "Images\$name") {
            throw "Expected a direct ImageFile on $key"
        }
        if ($AllNodes) {
            $transforms = $element.SelectNodes("Matrix | SCType[@ID='Matrix' or @Type='Matrix']")
            $xmlPoses[$key] = @($transforms | ForEach-Object { $_.OuterXml })
        }
    }
}
$load.Start()
$load.SetSCCollectionItems($reader::LoadSCCollectionItemsFromPath($path), $path)
$mechanisms = $swissData::LoadSwissTypeMachineFromXML($load).GetAwaiter().GetResult()
if ($HolderStages) { $holderStates.AfterLoad = & $holderReader -Machine $mechanisms[0] }
if ($ImageStages) { $stages.AfterLoad = Get-SwissImageHashes }
$restored = $mechanisms[0].GetNodeByNodeType([Assets.Scripts.Model.Mechanisms.SwissTypeMachine+STM_NodeType]::B)
$joint = $restored.GetIncomingMovableConnection()
$position = $restored.Location.Value.Position
if ($ProbeFixed) {
    # Capture what survived the stock writer and loader without changing the saved schema.
    $fixedReport = [ordered]@{
        TemplateNodes = $templateNodes
        Before = $Machine.Nodes.Count
        After = $mechanisms[0].Nodes.Count
        Roles = @($fixedChildren | ForEach-Object { [string]$Machine.GetNodeTypeByNode($_) })
        Parents = @($fixedChildren | ForEach-Object { [string]$Machine.GetNodeTypeByNode($_.GetParent()) })
        ImagesBefore = @($fixedChildren | ForEach-Object { [IO.Path]::GetFileName($_.VisualModel.FileName) })
        ImagesAfter = @($mechanisms[0].Nodes | Where-Object { $_.VisualModel.FileName } |
            ForEach-Object { [IO.Path]::GetFileName($_.VisualModel.FileName) })
        XmlReferences = $doc.SelectNodes('//ImageFile').Count
    }
    if ($fixedReport.Before -ne $templateNodes + 4 -or $fixedReport.After -ne $templateNodes -or
        $fixedReport.ImagesAfter.Count -or $fixedReport.XmlReferences) {
        throw 'Swiss Fixed retention changed. Inspect the new schema before drawing conclusions.'
    }
}
if (!$MeasureCenter -and ($position.X -ne $center.X -or $position.Y -ne $center.Y -or $position.Z -ne $center.Z)) {
    throw "Rotation center mismatch for $Variant"
}
if ($mechanisms.Count -ne 1 -or $restored.AxisParameters.Control -ne 'Manual' -or
    !$joint -or $joint.Min -ne 0 -or $joint.Max -ne 90 -or (!$ProbeFixed -and $Machine.Nodes.Count -ne $mechanisms[0].Nodes.Count)) {
    throw "Restored machine does not match $Variant"
}
$matchesCount = 0
foreach ($source in $Machine.Nodes) {
    if ($ProbeFixed -and $source -in $fixedChildren) { continue }
    $target = $mechanisms[0].GetNodeByNodeType($Machine.GetNodeTypeByNode($source))
    $expectedAddress = if ($RenameB -and $source -eq $axis) { 'B' } else { $source.AxisParameters.Address }
    $assigned = !$ProbeFixed -and (!$PairInputs -or [string]$Machine.GetNodeTypeByNode($source) -in $imageRoles)
    if (!$target -or $expectedAddress -ne $target.AxisParameters.Address -or
        $source.GetParent().AxisParameters.Address -ne $target.GetParent().AxisParameters.Address -or
        ($assigned -and ($target.VisualModel.FileName -ne $source.VisualModel.FileName -or ![IO.File]::Exists($target.VisualModel.FileName))) -or
        (!$assigned -and $target.VisualModel.FileName)) {
        throw "Node, address, parent or file mismatch in $Variant at $($source.Name)"
    }
    $matchesCount++
    if ($source.GetIncomingConnectionType() -eq 'Linear') {
        $d = $source.GetIncomingMovableConnection().DirectionD
        $dd = $target.GetIncomingMovableConnection().DirectionD
        if ($d.X -ne $dd.X -or $d.Y -ne $dd.Y -or $d.Z -ne $dd.Z) {
            throw "Direction mismatch for $Variant at $($source.Name) $d vs $dd"
        }
    }
}
if ($SpindleBuild) {
    if ($ext::GetChildByType($load.MachineCollectionItem,'GUID').DefaultValue -cne $guid -or
        $ext::GetChildByType($load.MachineCollectionItem,'Name').DefaultValue -cne $id) { throw 'Machine identity changed' }
    $report = [ordered]@{
        folder = $Folder
        xmlPath = $path
        xmlSha256 = (Get-FileHash -LiteralPath $path).Hash.ToLowerInvariant()
        frames = & "$PSScriptRoot/Read-SwissAssemblyFrames.ps1" -Machine $mechanisms[0]
        images = & "$PSScriptRoot/Read-SwissSpindleImages.ps1" -Machine $mechanisms[0] -Folder $Folder -AllNodes:$AllNodes
    }
    if ($AllNodes) { $report.xmlMatrices = $xmlPoses }
    return [pscustomobject]$report
}
$maxError = 0
foreach ($angle in 0,45,90) {
    $value = [Func[Assets.Scripts.Model.MachineNode,Nullable[double]]] {
        param($item)
        if ($item -eq $restored) { return [double]$angle }
        return $null
    }
    $fixed = $mechanisms[0].GetNodeRealWorldD($restored.GetParent(),$value)
    $moving = $mechanisms[0].GetNodeRealWorldD($restored,$value)
    if (!$angle) { $zeroFixed = $fixed; $zeroMoving = $moving }
    $dot = 0.0
    foreach ($r in 0..2) {
        foreach ($c in 0..3) {
            $maxError = [Math]::Max([double]$maxError,[Math]::Abs($fixed[$r,$c] - $zeroFixed[$r,$c]))
        }
        $maxError = [Math]::Max([double]$maxError,[Math]::Abs($moving[$r,3] - $zeroMoving[$r,3]))
        $dot += $moving[$r,0] * $zeroMoving[$r,0]
    }
    $maxError = [Math]::Max([double]$maxError,[Math]::Abs($dot - [Math]::Cos($angle * [Math]::PI / 180)))
}
if (![double]::IsFinite($maxError) -or $maxError -gt 1e-8) { throw "Unexpected movement in $Variant ($maxError)" }
if ($Blocks) {
    $machineBack = $mechanisms[0]
    $main = $machineBack.BTools1BlockNode.GetChilds()
    $sub = $machineBack.BTools2BlockNode.GetChilds()
    $turn = $machineBack.X1TurnBlockNode.GetChilds()
    if ($Blocks -in 'AtLimit','OverLimit') {
        if ($machineBack.AxialToolsThickness -ne 23.75 -or ($turn.N -join ',') -ne (1..9 -join ',') -or
            ($main.N -join ',') -ne (11..19 -join ',') -or $sub.Count -ne 0) { throw "Unexpected capacity $path" }
        [pscustomobject]@{
            Template = $Variant
            Requested = $Machine.BTools1BlockNode.GetChilds().Count
            X1Turn = $turn.Count
            BTools1 = $main.Count
            Thickness = $machineBack.AxialToolsThickness
            File = $path
        }
        return
    }
    if ($main.Count -ne 1 -or $sub.Count -ne 0 -or $turn.Count -ne 1 -or $turn[0].N -ne 7 -or
        $main[0].N -ne $(if ($Blocks -eq 'Sub') {22} else {11})) { throw "Unexpected block layout $path" }
    $val = $main[0].Location.Value.Position
    $lathe = $turn[0].Location.Value.Position
    $params = $doc.SelectNodes('//MachineDimensions/AxialTools/*[N]')
    $savedPoint = @($params[0].X.DefaultValue,$params[0].Y.DefaultValue,$params[0].Z.DefaultValue) -join ' '
    $readPoint = @($val.X,$val.Y,$val.Z) -join ' '
    if ($params.Count -ne 1 -or $params[0].N.DefaultValue -ne [string]$main[0].N -or
        (!$measureHolderPositions -and (
            $savedPoint -ne $(if ($Blocks -eq 'Sub') {'-1 -2 3'} else {'-2 -1 -3'}) -or
            $readPoint -ne $(if ($Blocks -eq 'Sub') {'2 1 -3'} else {'1 2 3'}) -or
            (@($lathe.X,$lathe.Y,$lathe.Z) -join ' ') -ne '1 2 3'))) {
        throw "Unexpected holder position $path"
    }
    if ($HolderPoses) {
        if ((!$MeasureAngles -and ([double]$joint.Home -ne $Initial -or [double]$joint.DesignTimeValue -ne $Design)) -or
            $restored.GetParent().AxisParameters.Address -ne 'X1') { throw "Axis mismatch $id" }
        $x1 = $machineBack.GetNodeRealWorldD($restored.GetParent(), $null)
        function Get-X1Matrix($node) {
            $world = $machineBack.GetNodeRealWorldD($node, $null)
            # R_X1^T * R_world, R_X1^T * (t_world - t_X1) for rigid poses.
            foreach ($r in 0..2) {
                foreach ($c in 0..3) {
                    $sum = 0.0
                    foreach ($k in 0..2) {
                        $entry = $world[$k,$c]
                        if ($c -eq 3) { $entry -= $x1[$k,3] }
                        $sum += $x1[$k,$r] * $entry
                    }
                    $sum
                }
            }
            0; 0; 0; 1
        }
        $pose = [ordered]@{
            Template = $Variant
            Parent = $restored.GetParent().AxisParameters.Address
            Initial = [double]$joint.Home
            Design = [double]$joint.DesignTimeValue
            AxisB = @(Get-X1Matrix $restored)
            Lathe7 = @(Get-X1Matrix $turn[0])
            Axial11 = @(Get-X1Matrix $main[0])
            File = $path
        }
        if ($ProbeFixed) { $pose.FixedReport = $fixedReport }
        if ($ImageStages) { $pose.ImageStages = $stages }
        if ($HolderStages) { $pose.HolderStages = $holderStates }
        if ($MeasureAngles) {
            $pose.Requested = @($Initial, $Design)
            $pose.Assigned = $assignedAngles
            $pose.AngleTypes = $angleTypes
            # Inspect inherited properties on the loaded copy, including fields omitted from XML.
            function Get-SwissTemplateField([string] $query) {
                $node = $load.MachineCollectionItem
                foreach ($key in $query.Split('/')) {
                    $child = $ext::GetChildByType($node, $key)
                    if (!$child) { $child = $ext::GetChildById($node, $key) }
                    if (!$child) { throw "Missing $query" }
                    $node = $child
                }
                return $node.DefaultValue
            }
            $pose.Group = Get-SwissTemplateField 'Group'
            $pose.Image = Get-SwissTemplateField 'Image'
            $pose.ParameterName = Get-SwissTemplateField 'Schema/AxisY1/AxisX1/AxisB/ParameterName'
            $pose.Address = Get-SwissTemplateField 'MachineStateParameters/AxisBPos/Address'
        }
        if ($SocketPairs) {
            if ($doc.SelectSingleNode('/SCCollection/SCType/GUID').DefaultValue -ne $guid) { throw "Missing GUID $id" }
            $stored = $doc.SelectSingleNode('//MachineDimensions/AxialTools/Thickness')
            if ($MeasureCenter) {
                $pose.Requested = $MeasureCenter + @($Thickness)
                $pose.Assigned = $assignedDimensions
                $pose.DimensionTypes = @($assignedDimensions | ForEach-Object { $_.GetType().FullName })
                $pose.Loaded = @($position.X,$position.Y,$position.Z,$machineBack.AxialToolsThickness)
            }
            if ($params[0].Name -ne 'Tool1' -or !$stored -or (!$MeasureCenter -and
                ([double]$stored.DefaultValue -ne $Thickness -or $machineBack.AxialToolsThickness -ne $Thickness))) {
                throw "Axial block mismatch $id"
            }
            $pose.Thickness = $machineBack.AxialToolsThickness
            $pose.X1TurnNumbers = @($turn[0].N)
            $pose.BTools1Numbers = @($main[0].N)
            $pose.BTools2Numbers = @($sub | ForEach-Object { $_.N })
        }
        [pscustomobject]$pose
        return
    }
    [pscustomobject]@{
        Template = $Variant
        Blocks = $Blocks
        X1Turn = $turn[0].N
        X1Position = @($lathe.X,$lathe.Y,$lathe.Z) -join ' '
        Main = $main[0].N
        StoredPosition = $savedPoint
        MainPosition = $readPoint
        SubCount = $sub.Count
        File = $path
    }
    return
}
[pscustomobject]@{
    Template = $Variant
    InputAddress = $axis.AxisParameters.Address
    OutputAddress = $restored.AxisParameters.Address
    Before = $axis.GetParent().AxisParameters.Address
    After = $restored.GetParent().AxisParameters.Address
    Control = $restored.AxisParameters.Control
    Min = $joint.Min
    Max = $joint.Max
    Center = @($position.X,$position.Y,$position.Z) -join ' '
    Nodes = $matchesCount
    MaxError = $maxError
    File = $path
}
