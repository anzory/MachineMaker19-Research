#requires -Version 7.0
# Called only from Probe-FixedImages.ps1 after validating and locking the pinned transfer fixture.
# Use its MachineCore host, the original mechanism and its checked frames as the reference.
$enabled=[Assets.Scripts.Model.MachineScheme.SCTypeAttribute]::Enabled
$xmlName=$job.id+'.xml'
if ((Get-FileHash -LiteralPath $path).Hash -ne '519498217aeafd381c4ceab1703a07aa88924d8a201a2d98be268cd85478c38c' -or
    $entry.GetAttribute('Enabled') -cne 'True' -or $doc.DocumentElement.ChildNodes.Count -ne 2) {
    throw 'expected published reference-mcp20'
}

function Assert-CollectionItems($items, $count) {
    if ($items.Count -ne $count -or $items[0].Id -cne $job.id -or $items[0].Type -cne 'AbstractMachine' -or
        $ext::HasAttribute($items[0],$enabled)) {throw 'unexpected machine attributes after loading'}
    for ($i=1; $i -lt $count; $i++) {
        $item=$items[$i]
        if ($item.Id -cne 'SchemeContentHash' -or $item.Type -cne 'String' -or
            $item.DefaultValue -or $ext::HasAttribute($item,$enabled)) {throw 'unexpected loaded top-level field'}
    }
}

function New-ReadSession($items,$xmlPath) {
    $session=[Assets.Scripts.Model.Assembly.AssemblyDeserializationSession]::new()
    [MM19LayoutHost]::LoadSession=$session
    $session.Start()
    $session.SetSCCollectionItems($items,$xmlPath)
    if (![object]::ReferenceEquals($items[0],$session.MachineCollectionItem)) {throw 'session selection'}
    return $session
}

function Assert-ReadMechanism($session,$directory) {
    [MM19LayoutHost]::LoadSession=$session
    $result=$conv::LoadMechanismFromXML($session.Schema,$directory,$true).GetAwaiter().GetResult()
    if ($result.Count -ne 1 -or $result[0].Nodes.Count -ne 10 -or $result[0].AxesCount -ne 9) {throw 'reload'}
    $restored=Get-ReferenceFrame $result[0]
    if ($restored.Count -ne $frames.Count) {throw 'reloaded frame count'}
    foreach ($key in $frames.Keys) {
        if (!$restored.Contains($key)) {throw 'reloaded frame missing'}
        foreach ($i in 0..15) {
            if ($restored[$key][$i] -ne $frames[$key][$i]) {throw "reloaded frame $key at $i"}
        }
    }
    $images=@{}
    foreach ($node in $result[0].Nodes) {
        $prior=@($back[0].Nodes | Where-Object Name -CEQ $node.Name)
        if ($prior.Count -ne 1 -or $node.AxisParameters.Address -cne $prior[0].AxisParameters.Address -or
            $node.GetIncomingConnectionType() -ne $prior[0].GetIncomingConnectionType() -or
            $node.GetIncomingConnectionPlace($true).Connection.Parent.Owner.Name -cne
            $prior[0].GetIncomingConnectionPlace($true).Connection.Parent.Owner.Name) {throw 'reloaded joint'}
        $original=$prior[0].VisualModel.FileName
        $actual=$node.VisualModel.FileName
        if (!$original) {
            if ($actual) {throw 'extra image'}
            continue
        }
        $key=[IO.Path]::GetFileNameWithoutExtension($original)
        if (!$matrices.ContainsKey($key) -or $actual -cne (Join-Path $directory "Images/$key.osd")) {
            throw 'unexpected image path'
        }
        $images.Add($key,$true)
        $pose=[Assets.Scripts.Model.OSD.OSDReader]::GetMatrixFromOSD($actual)
        foreach ($r in 0..3) {foreach ($c in 0..3) {
            if ($pose[$r,$c] -ne $matrices[$key][4*$r+$c]) {throw "reloaded image $key"}
        }}
    }
    if ($images.Count -ne 8) {throw 'reloaded image count'}
}

function Test-CollectionWrite($items,$stage,$useTemplates,$pass) {
    Assert-CollectionItems $items ($pass+1)
    $directory=Join-Path $CaseRoot "collection-$useTemplates-$stage"
    New-Item -ItemType Directory -Path $directory | Out-Null
    Copy-Item -LiteralPath "$folder/Images" -Destination $directory -Recurse
    Copy-Item -LiteralPath "$folder/Preview.bmp" -Destination $directory
    $output=Join-Path $directory $xmlName
    if (!$writer::SaveToPath($items,$output)) {throw 'collection write failed'}
    $expected=switch ($pass) {
        0 {'b4c61721263b12fe24c28b1f2000be7489ef08f7edd020c0254cfe0b48f83f45'}
        1 {'f2079e2e4abaaf70d7902bbdd9ee787394397cb9b937a84e6c25ae9d6668d45d'}
        2 {'8fd7aded219c1b8e5fc85b4cb6356b45633078472584eda6f5e7316fd083cec1'}
        default {throw 'unknown collection variant'}
    }
    $size=@(7837,7888,7939)[$pass]
    if ((Get-Item -LiteralPath $output).Length -ne $size -or (Get-FileHash -LiteralPath $output).Hash -ne $expected) {
        throw "unexpected bytes at $stage"
    }
    $saved=[xml][IO.File]::ReadAllText($output)
    $machineEntry=$saved.DocumentElement.FirstChild
    $fields=$saved.SelectNodes("/SCCollection/SCType[@ID='SchemeContentHash']")
    if (!$writer::CheckSchemeContentHash($saved) -or $machineEntry.InnerXml -cne $entry.InnerXml -or
        $machineEntry.HasAttribute('Enabled') -or $fields.Count -ne $pass+1 -or
        $fields[$pass].DefaultValue -cnotmatch '^[0-9a-f]{64}\z') {throw 'collection metadata'}
    for ($i=0; $i -lt $pass; $i++) {
        if ($fields[$i].HasAttribute('DefaultValue')) {throw 'expected empty field'}
    }
    $reloaded=$loader::LoadSCCollectionItemsFromPath($output,$useTemplates)
    Assert-CollectionItems $reloaded ($pass+2)
    $reader=New-ReadSession $reloaded $output
    Assert-ReadMechanism $reader $directory
    foreach ($name in $job.hashes.Keys) {
        $digest=if ($name -ceq $xmlName) {$expected} else {$job.hashes[$name]}
        if ((Get-FileHash -LiteralPath (Join-Path $directory $name)).Hash -ne $digest) {throw 'changed file'}
    }
    if ($stage -eq 'raw') {
        Test-CollectionWrite ($loader::LoadSCCollectionItemsFromPath($output,$useTemplates)) 'second' $useTemplates 2
    } elseif ($stage -eq 'selected') {
        Test-SelectedMachine $output 'selected-again'
    }
}

function Test-SelectedMachine($sourcePath,$stage) {
    # Read the intact two-item fixture. Export only the machine selected by a fresh session.
    # This single-machine control is not a general way to preserve collections with extra types.
    $all=$loader::LoadSCCollectionItemsFromPath($sourcePath,$false)
    Assert-CollectionItems $all 2
    $session=New-ReadSession $all $sourcePath
    $selected=[Collections.Generic.List[Assets.Scripts.Model.MachineScheme.SCType]]::new()
    $selected.Add($session.MachineCollectionItem)
    Test-CollectionWrite $selected $stage $false 0
}

try {
    Test-SelectedMachine $path 'selected'
    foreach ($useTemplates in $true,$false) {
        Test-CollectionWrite ($loader::LoadSCCollectionItemsFromPath($path,$useTemplates)) 'raw' $useTemplates 1
        foreach ($stage in 'session','mechanism') {
            $inputItems=$loader::LoadSCCollectionItemsFromPath($path,$useTemplates)
            Assert-CollectionItems $inputItems 2
            $session=New-ReadSession $inputItems $path
            if ($stage -eq 'mechanism') {Assert-ReadMechanism $session $folder}
            Test-CollectionWrite $session.SCCollectionItems $stage $useTemplates 1
        }
    }
} finally {
    [MM19LayoutHost]::LoadSession=$load
}
