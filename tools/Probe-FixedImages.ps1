#requires -Version 7.0
# Run only from the fixed-image verification scripts, in a fresh pwsh process for each generated case.
param(
    [Parameter(Mandatory)] [string] $MachineMaker,
    [Parameter(Mandatory)] [string] $CamExe,
    [Parameter(Mandatory)] [string] $Server,
    [Parameter(Mandatory)] [string] $CaseRoot,
    [ValidateSet('none','X','Z','XZ')] [string] $Variant = 'XZ',
    [ValidateSet('AB','BA','12','21')] [string] $SiblingOrder,
    [switch] $WithoutX,
    [switch] $OccurrencePlan,
    [switch] $ReadTransferred,
    [switch] $ReferencePlan,
    [switch] $CollisionPairProbe,
    [switch] $FacetImages,
    [ValidateSet('Control','Fresh','Fields','Reference','Full','Selective','FullMarked','SelectiveMarked','SelectiveEditor')]
    [string] $CardCase
)
$ErrorActionPreference = 'Stop'
if ($FacetImages -and !$CollisionPairProbe) {throw 'expected isolated collision probe'}
if ($CardCase -and (!$OccurrencePlan -or $ReadTransferred)) {throw 'expected isolated card case'}
if ($ReferencePlan -and $CardCase -ne 'Selective') {throw 'expected a synthetic reference case'}
if ($CardCase -eq 'SelectiveEditor') {
    $files=Join-Path $MachineMaker 'MachineMaker_Data'
    $settingsHash=(Get-FileHash -LiteralPath (Join-Path $files 'globalgamemanagers')).Hash
    $assemblyHash=(Get-FileHash -LiteralPath (Join-Path $files 'Managed/Assembly-CSharp.dll')).Hash
    $coreHash=(Get-FileHash -LiteralPath (Join-Path $files 'Managed/MachineCore.dll')).Hash
    $builds=Get-Content -Raw -LiteralPath "$PSScriptRoot/../contracts/layout/editor-builds.json" | ConvertFrom-Json
    $matchesForBuild=@($builds | Where-Object {
        $_.globalManagersSha256 -eq $settingsHash -and $_.assemblySha256 -eq $assemblyHash -and
        $_.coreSha256 -eq $coreHash -and $_.isNightBuildVersion -is [bool]
    })
    if ($matchesForBuild.Count -ne 1) {throw 'unreviewed editor build'}
    $editorBuild=$matchesForBuild[0]
}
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
$loader=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeDeserializer]

$id='MillMachine_3d_Z_Tool_YX_Workpiece'
$type=[Reflection.Assembly]::LoadFrom($Server).GetType('MachineMakerMcp.MillingResources',$true)
$resources=$type.GetMethod('Load').Invoke($null,@($MachineMaker))
$geo=$type.GetProperty('Geometry').GetValue($resources)
$extText=$type.GetProperty('Extensions').GetValue($resources)
[Assets.Scripts.Model.Mechanisms.GenericGeometryTemplate]::TextLoader=[Func[string,string]] { param($name) if($name -eq $id){return $geo};throw 'unexpected layout' }
$loader::InternalResourceText=[Func[string,string]] { param($resource) if([IO.Path]::GetFileName($resource) -eq 'MillingMachineExtensions'){return $extText};throw 'unexpected resource' }
$ids=[Assets.Scripts.Model.Mechanisms.GenericMillingGeometry]::SupportedTemplates
if($id -notin $ids){throw "template missing: $ids"}
$machine=[Assets.Scripts.Model.Mechanisms.MillingMachine]::new()
$machine.EnableGeneric()
if (!$machine.ChangeKinematicsByTemplateType($id)) {throw 'template failure'}
$writer=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeSerializer]
$conv=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeDataConverter]
$data=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeData.MillingMachineData]
$ext=[Assets.Scripts.Model.MachineScheme.SCTypeExtensions]

if ($CollisionPairProbe) {
    if ($ReadTransferred -or $OccurrencePlan -or $ReferencePlan -or $CardCase) {throw 'isolated collision probe only'}
    . "$PSScriptRoot/Test-CollisionPair.ps1"
    return
}

function Get-ReferenceFrame($mechanism) {
    $frames=[ordered]@{}
    foreach ($key in 'Tool','Workpiece') {
        $connectors=@($mechanism."${key}Connectors")
        if ($connectors.Count -ne 1) {throw 'unexpected holder count'}
        $place=$connectors[0]
        $frames[$key]=$mechanism.GetConnectionPlaceLocationFromBaseD($place)
        $frames[$key+'Local']=$place.Location.MatrixD
    }
    foreach ($node in $mechanism.Nodes) {
        $address=$node.AxisParameters.Address
        if ($address) { $frames[$address]=$node.Location.MatrixD }
    }
    $result=[ordered]@{}
    foreach ($key in $frames.Keys) {
        $result[$key]=@(foreach ($r in 0..3) {foreach ($c in 0..3) { $frames[$key][$r,$c] }})
    }
    return $result
}

$referenceCopy=$false
if ($ReadTransferred) {
    $job=Get-Content -LiteralPath "$CaseRoot/transfer.json" -Raw | ConvertFrom-Json -AsHashtable
    $referenceCopy=$job.ContainsKey('axisY')
}
$plan=Get-Content -LiteralPath "$CaseRoot/cases.json" -Raw | ConvertFrom-Json -AsHashtable
$nodes=@{}
if ($OccurrencePlan) {
    if ($SiblingOrder -or $WithoutX) {throw 'conflicting case options'}
    foreach ($key in $plan.Keys) {
        if ($referenceCopy -and $key -ceq 'Base') {
            $nodes[$key]=$machine.BaseNode
            continue
        }
        $emptyX=$referenceCopy -and $key -ceq 'X' -and $plan[$key].source -ceq 'Empty'
        if ($key -cnotmatch '^[XYZ](Part[A-F0-9]{16})?\z' -or
            (!$emptyX -and $plan[$key].source -cnotin 'Slide','Head')) {throw 'unexpected fixture key'}
        $axis=$key.Substring(0,1)
        $parent=$machine.Nodes | Where-Object { $_.AxisParameters.Address -eq $axis }
        if ($key.Length -eq 1) {
            $nodes[$key]=$parent
        } else {
            $nodes[$key]=$machine.AddNode($key,$parent,[Assets.Scripts.Model.MachineNode+ConnectionType]::Fixed)
        }
    }
} else {
    foreach($axis in 'X','Z'){
        $parent=$machine.Nodes | Where-Object { $_.AxisParameters.Address -eq $axis }
        if (!$WithoutX -or $axis -ne "X") { $nodes[$axis]=$parent }
        if ($SiblingOrder) {
            if ($axis -eq 'X') {
                foreach ($suffix in $SiblingOrder.ToCharArray()) {
                    $part = 'XPart' + $suffix
                    $nodes[$part]=$machine.AddNode($part,$parent,[Assets.Scripts.Model.MachineNode+ConnectionType]::Fixed)
                }
            }
        } elseif ($Variant.Contains($axis)){
            $nodes[$axis+'Aux']=$machine.AddNode($axis+'Aux',$parent,[Assets.Scripts.Model.MachineNode+ConnectionType]::Fixed)
        }
    }
}

if ($ReadTransferred) {
    $imageCount=if ($referenceCopy) {8} else {3}
    if (!$OccurrencePlan -or $nodes.Count -ne $imageCount) {throw 'unexpected transferred image count'}
    $hasCard=$job.ContainsKey('bitmapPresent')
    if ($referenceCopy) {
        if ($job.id -cnotmatch '^MM_[a-f0-9]{32}\z' -or $job.bitmapPresent -isnot [bool] -or
            !$job.bitmapPresent -or $job.axisY.Count -ne 3) {throw 'reference identity'}
    } elseif ($hasCard) {
        if ($job.id -cnotmatch '^MM09_[a-f0-9]{32}\z' -or $job.bitmapPresent -isnot [bool]) {
            throw 'card identity'
        }
    } elseif ($job.id -cnotmatch '^MM_[a-f0-9]{32}\z') {throw 'draft identity'}
    $folder=Join-Path $CaseRoot 'Копия станка'
    $path=Join-Path $folder ($job.id+'.xml')
    $locks=[Collections.Generic.List[IO.FileStream]]::new()
    try {
        # Deny fallback to the private fixture while its relocated copy is being loaded.
        $files=@($job.id+'.xml') + @($nodes.Keys | ForEach-Object {"Images/$_.osd"})
        if ($hasCard) {$files+='Preview.bmp'}
        foreach ($name in $files) {
            $source=Join-Path $job.source $name
            $locks.Add([IO.File]::Open($source,[IO.FileMode]::Open,[IO.FileAccess]::Read,[IO.FileShare]::None))
            try {
                [IO.File]::OpenRead($source).Dispose()
                throw 'unexpected shared access to original file'
            } catch [IO.IOException] {
                if (($_.Exception.HResult -band 65535) -ne 32) {throw}
            }
            $target=Join-Path $folder $name
            if ($name -ceq 'Preview.bmp' -and !$job.bitmapPresent) {
                if (Test-Path -LiteralPath $target) {throw 'unexpected bitmap'}
            } elseif ((Get-FileHash -LiteralPath $target).Hash -ne $job.hashes[$name]) {throw 'copy hash'}
        }
        $doc=[xml][IO.File]::ReadAllText($path)
        if (!$writer::CheckSchemeContentHash($doc)) {throw 'scheme hash'}
        $entry=$doc.SelectSingleNode("/SCCollection/SCType[@Type='AbstractMachine' and @ID='$($job.id)']")
        if ($entry.GUID.DefaultValue -cne $job.guid -or
            $entry.SelectSingleNode('Name').DefaultValue -cne $job.id) {throw 'identity'}
        $load=[MM19LayoutHost]::LoadSession
        $load.Start()
        $load.SetSCCollectionItems($loader::LoadSCCollectionItemsFromPath($path),$path)
        $back=$conv::LoadMechanismFromXML($load.Schema,$folder,$true).GetAwaiter().GetResult()
        $count=if ($referenceCopy) {10} else {7}
        if ($back.Count -ne 1 -or $back[0].Nodes.Count -ne $count -or $back[0].AxesCount -ne ($count-1)) {throw 'count'}
        if ($hasCard) {
            $item=$load.MachineCollectionItem
            $caption=if ($referenceCopy) {$job.id} else {'MM09 card test'}
            if ($item.Caption -cne $caption -or
                $ext::GetChildByType($item,'GUID').DefaultValue -cne $job.guid -or
                $ext::GetChildByType($item,'Name').DefaultValue -cne $job.id -or
                $ext::GetChildByType($item,'Group').DefaultValue -cne 'Milling' -or
                $ext::GetChildByType($item,'Image').DefaultValue -cne 'Preview.bmp') {throw 'card metadata'}
            if ($referenceCopy) {
                $version=$ext::GetChildById($item,'MachineMakerVersion')
                $flag=[Assets.Scripts.Model.MachineScheme.SCTypeAttribute]::IsNightBuildVersion
                if ($version.DefaultValue -cne '20.0.1.7' -or !$ext::HasAttribute($version,$flag) -or
                    $ext::GetAttributeValue($version,$flag) -cne 'False') {throw 'reference editor metadata'}
            }
        }
        $seen=@{}
        $matrices=@{}
        foreach ($node in $back[0].Nodes) {
            $seen.Add($node.Name,$true)
            $orig=@($machine.Nodes | Where-Object Name -CEQ $node.Name)
            if ($orig.Count -ne 1) {throw 'name'}
            $ref=$orig[0]
            $parent=$node.GetIncomingConnectionPlace($true).Connection.Parent.Owner
            if ($parent.Name -cne $ref.GetIncomingConnectionPlace($true).Connection.Parent.Owner.Name -or
                $node.GetIncomingConnectionType() -ne $ref.GetIncomingConnectionType() -or
                $node.AxisParameters.Address -cne $ref.AxisParameters.Address) {throw 'joint'}
            # The aligned axes are checked separately via Get-ReferenceFrame below.
            if (!$referenceCopy -or !$node.AxisParameters.Address) {
                foreach ($r in 0..3) {foreach ($c in 0..3) {
                    if ($node.Location.MatrixD[$r,$c] -ne $ref.Location.MatrixD[$r,$c]) {throw 'joint pose'}
                }}
            }
            $key=if ($referenceCopy -and $node -eq $back[0].BaseNode) {'Base'}
                 elseif ($nodes.ContainsKey($node.Name)) {$node.Name} else {$node.AxisParameters.Address}
            if (!$key -or !$nodes.ContainsKey($key)) {
                if ($node.VisualModel.FileName) {throw 'extra image'}
                continue
            }
            if (!$referenceCopy -and $key -cne 'X' -and $key -cnotmatch '^XPart') {throw 'unexpected sample'}
            if ($key -cmatch '^[XYZ]Part' -and ($node.AxisParameters.Address -or
                $node.GetIncomingConnectionType() -ne 'Fixed' -or $parent.AxisParameters.Address -cne $key.Substring(0,1))) {
                throw 'unexpected fixed node'
            }
            $target=Join-Path $folder "Images/$key.osd"
            if ($node.VisualModel.FileName -cne $target) {throw 'nonlocal reference'}
            $pose=[Assets.Scripts.Model.OSD.OSDReader]::GetMatrixFromOSD($target)
            $values=foreach ($r in 0..3) {foreach ($c in 0..3) {$pose[$r,$c]}}
            $matrices.Add($key,$values)
        }
        if ($matrices.Count -ne $imageCount -or $locks.Count -ne $files.Count) {throw 'missing file'}
        if ($referenceCopy) {
            $frames=Get-ReferenceFrame $back[0]
            $matrixData=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeData.MatrixData]
            $axisNode=$ext::GetChildById($load.Schema,'AxisY')
            $exact=$matrixData::GetMatrix_Pos_FromAxisNodeD($axisNode,$null,$false,$false)
            $axis=@($back[0].Nodes | Where-Object { $_.AxisParameters.Address -ceq 'Y' })
            if ($axis.Count -ne 1) {throw 'expected AxisY'}
            $joint=$axis[0].Location.MatrixD
            $image=[MachineCore.Mathematics.Matrix4x4D]::Identity
            $numeric=[Assets.Scripts.Model.MachineScheme.SCType]::new()
            $matrixData::SetMatrixDataD($numeric,[ref]$joint,[ref]$image,'',$true,$false)
            $rounded=$matrixData::GetMatrix_Pos_FromAxisNodeD($numeric,$null,$false,$false)
            $expectedRounded=@(-160.12,125.13,-449.11)
            foreach ($i in 0..2) {
                $component='XYZ'[$i].ToString()
                if ($exact.$component -ne [double]$job.axisY[$i] -or
                    $rounded.$component -ne $expectedRounded[$i]) {throw "AxisY precision $component"}
            }
            $resaved=Join-Path $CaseRoot 'collection-only.xml'
            if ((Test-Path -LiteralPath $resaved) -or
                !$writer::SaveToPath($loader::LoadSCCollectionItemsFromPath($path),$resaved)) {throw 'collection save'}
            # Compare the machine contents separately from collection-level metadata.
            $roundtrip=[xml][IO.File]::ReadAllText($resaved)
            $other=$roundtrip.SelectSingleNode("/SCCollection/SCType[@Type='AbstractMachine' and @ID='$($job.id)']")
            if ($other.InnerXml -cne $entry.InnerXml -or $other.Caption -cne $entry.Caption) {
                throw 'machine contents changed during collection save'
            }
            if ((Get-FileHash -LiteralPath $resaved).Hash -eq $job.hashes[$job.id+'.xml'] -or
                $other.HasAttribute('Enabled') -or
                $roundtrip.SelectNodes("/SCCollection/SCType[@ID='SchemeContentHash']").Count -ne 2) {
                throw 'unexpected collection metadata'
            }
            if ($frames.Count -ne 7) {throw 'unexpected frames'}
            foreach ($key in 'X','Y','Z','Tool','ToolLocal','Workpiece','WorkpieceLocal') {
                $values=$frames[$key]
                if ($values.Count -ne 16) {throw 'missing frame'}
                foreach ($i in 0..15) {
                    $expected=if ($i % 5 -eq 0) {1.0}
                              elseif ($key -in 'Y','Workpiece' -and $i -in 3,7,11) {$job.axisY[($i-3)/4]}
                              else {0.0}
                    if ($values[$i] -ne [double]$expected) {throw "unexpected frame $key at $i"}
                }
            }
            if ($job.id -ceq 'MM_772a45664eec40bfb518478b5682f5f9') {
                & "$PSScriptRoot/Test-ReferenceCollection.ps1"
            }
        }
        $matrices | ConvertTo-Json -Compress
    } finally {
        foreach ($handle in $locks) {$handle.Dispose()}
    }
    return
}

# Pin the exact bytes for each occurrence before creating any draft directory.
$payloads=@{}
foreach ($key in $nodes.Keys) {
    $inputKey=if ($OccurrencePlan) {$plan[$key].source} elseif ($key.StartsWith('XPart')) {'Shared'} else {$key}
    if (!$payloads.ContainsKey($inputKey)) {
        $payloads[$inputKey]=[IO.File]::ReadAllBytes((Join-Path $CaseRoot "$inputKey.osd"))
    }
    $hash=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($payloads[$inputKey]))
    if ($hash -ne $plan[$key].sha256) {throw 'OSD_DIGEST_MISMATCH'}
}

function Set-ReferenceTranslation($location, $xyz) {
    if ($xyz.Count -ne 3) {throw 'expected three coordinates'}
    $pose=[MachineCore.Mathematics.Matrix4x4D]::Identity
    foreach ($r in 0..2) {
        if (![double]::IsFinite($xyz[$r])) {throw 'invalid translation'}
        $pose."m${r}3"=[double]$xyz[$r]
    }
    $location.SetMatrixD([ref]$pose)
}

if ($ReferencePlan) {
    $translations=Get-Content -Raw -LiteralPath "$CaseRoot/translations.json" | ConvertFrom-Json -AsHashtable
    foreach ($address in 'Z','Y','X') {
        $axis=@($machine.Nodes | Where-Object { $_.AxisParameters.Address -ceq $address })
        if ($axis.Count -ne 1) {throw 'unexpected axis count'}
        Set-ReferenceTranslation $axis[0].Location $translations[$address]
    }
    foreach ($key in 'Tool','Workpiece') {
        $places=@($machine."${key}Connectors")
        if ($places.Count -ne 1) {throw 'unexpected connector count'}
        Set-ReferenceTranslation $places[0].Location $translations[$key]
    }
    $initial=Get-ReferenceFrame $machine
}

function Invoke-FixedImageRoundTrip($machine, $nodes, $previous, $priorCard) {
    $save=[Assets.Scripts.Model.Assembly.AssemblySerializationSession]::new()
    $load=[Assets.Scripts.Model.Assembly.AssemblyDeserializationSession]::new()
    [MM19LayoutHost]::LoadSession=$load
    [MM19LayoutHost]::Assembly.Mechanisms.Clear()
    [MM19LayoutHost]::SaveSession=$save
    [MM19LayoutHost]::Mechanism=$machine
    $name="MM09_"+[guid]::NewGuid().ToString("N")
    if ($priorCard) { $name=$priorCard.id }
    $folder=Join-Path $CaseRoot $name
    if ($priorCard) { $folder=Join-Path $CaseRoot 'restored' }
    $images=Join-Path $folder Images
    if(Test-Path -LiteralPath $folder){throw 'occupied'}
    [void][IO.Directory]::CreateDirectory($images)
    $path=Join-Path $folder "$name.xml"
    $guid=[guid]::NewGuid().ToString("B")
    if ($priorCard) { $guid=$priorCard.guid }
    [MM19LayoutHost]::Assembly.Mechanisms.Add($machine)
    $save.Start()
    $save.SetMechanisms([MM19LayoutHost]::Assembly.Mechanisms)
    $save.SetSchemeMainFolder($folder)
    $collection=$loader::LoadInheritedFromAbstractMachine($name)
    $save.SetMachineCollection($collection)
    $collection.Caption=$name
    if ($CardCase) { $collection.Caption='MM09 card test' }
    if ($CardCase -in 'FullMarked','SelectiveMarked') {
        # A marker in the new in-memory test assembly only.
        [MM19LayoutHost]::Assembly.AssemblySettings.AssemblyDeveloper='MM09-test'
    }
    if ($CardCase -and $CardCase -ne 'Control' -and (!$previous -or $CardCase -ne 'Fresh')) {
        $info=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeData.MachineCollectionParametersData]
        $bmp=Join-Path $folder 'Preview.bmp'
        $inputBmp=Join-Path $CaseRoot 'Preview.bmp'
        if ($priorCard) {
            if ($priorCard.card.Image -cne 'Preview.bmp' -or $priorCard.card.Group -cne 'Milling') {
                throw 'unexpected first card'
            }
            $inputBmp=Join-Path (Split-Path $previous) $priorCard.card.Image
        }
        if ($priorCard -and $CardCase -eq 'Reference') {
            $bmp=$inputBmp
        } elseif ($CardCase -ne 'Fields') {
            [IO.File]::Copy($inputBmp,$bmp,$false)
        }
        if ($CardCase -in 'Selective','SelectiveMarked','SelectiveEditor') {
            [void]$ext::AddChildObject($collection, 'GUID', $guid)
            [void]$ext::AddChildObject($collection, 'Name', $name)
            [void]$ext::SetValueToFoundChildType($collection,'Image',[IO.Path]::GetFileName($bmp))
            [void]$ext::SetValueToFoundChildType($collection,'Group','Milling')
        } else {
            $info::SetAssemblyMachineInfo($collection,$machine,$name,'MM09 card test',$bmp,$guid)
        }
    } else {
        [void]$ext::AddChildObject($collection, 'GUID', $guid)
        [void]$ext::AddChildObject($collection, 'Name', $name)
    }
    $schema=$ext::GetChildByType($collection,'Schema')
    if(!$schema){$schema=$ext::GetChildById($collection,'Schema')}
    $ext::MakeObjectByType($schema,$collection.XMLObjectType)
    $schema.Parent=$collection

    foreach($key in $nodes.Keys){
        $node=$nodes[$key]
        $target=Join-Path $images "$key.osd"
        if ($previous) {
            $source=Join-Path $previous "$key.osd"
            if ($node.VisualModel.FileName -ne $source) {throw 'previous path'}
            $requested=[Assets.Scripts.Model.OSD.OSDReader]::GetMatrixFromOSD($source)
            [IO.File]::Copy($source,$target,$false)
        } else {
            $inputKey=if ($OccurrencePlan) {$plan[$key].source} elseif ($key.StartsWith('XPart')) {'Shared'} else {$key}
            $stream=[IO.File]::Open($target,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write)
            try { $stream.Write($payloads[$inputKey],0,$payloads[$inputKey].Length) }
            finally { $stream.Dispose() }
            $requested=[MachineCore.Mathematics.Matrix4x4D]::Identity
            foreach($r in 0..3){foreach($c in 0..3){$requested."m$r$c"=[double]$plan[$key].matrix[($r*4+$c)]}}
        }
        $node.VisualModel.FileName=$target
        $node.VisualModel.Location.SetMatrixD([ref]$requested)
    }
    [void]$data::SaveMillingMachine($schema,$machine)
    if ($CardCase -eq 'SelectiveEditor') {
        $metadata=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeData.MachineMakerData]
        $metadata::SetMachineMakerData($collection,$editorBuild.bundleVersion,$editorBuild.isNightBuildVersion)
    }
    if(!$writer::SaveToPath($save.GetResultSCCollection(), $path)){throw 'save'}
    $doc=[xml][IO.File]::ReadAllText($path)
    if(!$writer::CheckSchemeContentHash($doc)){throw 'hash'}
    $m=$doc.SelectSingleNode("/SCCollection/SCType[@ID='$name' and @Type='AbstractMachine']")
    if($m.GUID.DefaultValue -ne $guid -or $m.SelectSingleNode('Name').DefaultValue -ne $name){throw 'id'}

    $load.Start()
    $load.SetSCCollectionItems($loader::LoadSCCollectionItemsFromPath($path), $path)
    $back=$conv::LoadMechanismFromXML($load.Schema,$folder,$true).GetAwaiter().GetResult()
    if($back.Count -ne 1 -or $back[0].Nodes.Count -ne $machine.Nodes.Count){throw 'unexpected node count'}
    $seen=@{}
    foreach($node in $back[0].Nodes){
        $orig=@($machine.Nodes | Where-Object Name -eq $node.Name)
        if($orig.Count -ne 1){throw 'unexpected node'}
        $original=$orig[0]
        $parent=$node.GetIncomingConnectionPlace($true).Connection.Parent.Owner
        if($parent.Name -ne $original.GetIncomingConnectionPlace($true).Connection.Parent.Owner.Name -or
           $node.AxisParameters.Address -ne $original.AxisParameters.Address -or
           $node.GetIncomingConnectionType() -ne $original.GetIncomingConnectionType()){throw 'connection'}
        $key=if($nodes.ContainsKey($node.Name)){$node.Name}else{$node.AxisParameters.Address}
        if(!$key -or !$nodes.ContainsKey($key)){
            if($node.VisualModel.FileName){throw 'extra image'}
            continue
        }
        $seen.Add($key,$node)
        if($key.Length -gt 1 -and ($node.AxisParameters.Address -or
            $node.GetIncomingConnectionType() -ne 'Fixed' -or
            $parent.AxisParameters.Address -cne $key.Substring(0,1))){throw 'unexpected fixed child'}
        $file=Join-Path $images "$key.osd"
        if($node.VisualModel.FileName -ne $file){throw 'path'}
        $matrix=[Assets.Scripts.Model.OSD.OSDReader]::GetMatrixFromOSD($file)
        foreach($r in 0..3){foreach($c in 0..3){
            $value=[double]$plan[$key].matrix[($r*4+$c)]
            if(!([Math]::Abs($matrix[$r,$c]-$value) -lt 1e-8)){throw 'pose'}
        }}
    }
    if($seen.Count -ne $nodes.Count){throw 'missing image'}
    $report=[pscustomobject]@{id=$name;guid=$guid;nodes=$back[0].Nodes.Count;axesCount=$back[0].AxesCount}
    if ($ReferencePlan) {
        $report | Add-Member -NotePropertyName initial -NotePropertyValue $initial
        $report | Add-Member -NotePropertyName loadedFrames -NotePropertyValue (Get-ReferenceFrame $back[0])
    }
    if ($CardCase) {
        $item=$load.MachineCollectionItem
        if ($item.Caption -cne 'MM09 card test') {throw 'unexpected caption'}
        $versionNode=$ext::GetChildById($item,'MachineMakerVersion')
        if ($CardCase -eq 'SelectiveEditor') {
            if ($null -eq $versionNode -or $versionNode.DefaultValue -cne $editorBuild.bundleVersion) {
                throw 'editor version mismatch'
            }
            $flag=[Assets.Scripts.Model.MachineScheme.SCTypeAttribute]::IsNightBuildVersion
            if (!$ext::HasAttribute($versionNode,$flag) -or
                $ext::GetAttributeValue($versionNode,$flag) -cne $editorBuild.isNightBuildVersion.ToString()) {
                throw 'editor build flag mismatch'
            }
        } elseif ($null -ne $versionNode) {throw 'unexpected editor metadata'}
        $card=[ordered]@{}
        foreach ($field in 'Image','Group') {
            $child=$ext::GetChildByType($item,$field)
            $card[$field]=if ($null -ne $child) {$child.DefaultValue} else {$null}
        }
        $report | Add-Member -NotePropertyName card -NotePropertyValue $card
    }
    return @{report=$report;loaded=$back[0];images=$images;nodes=$seen}
}

# The second writer restores each visual pose from the first output before assigning a new path.
$first=Invoke-FixedImageRoundTrip $machine $nodes $null
if (!$SiblingOrder -and !$OccurrencePlan) {
    $first.report | ConvertTo-Json -Compress
    return
}
$directory=Split-Path $first.images
$before=Get-ChildItem -LiteralPath $directory -File -Recurse | Get-FileHash
$priorCard=if ($CardCase) {$first.report} else {$null}
$second=Invoke-FixedImageRoundTrip $first.loaded $first.nodes $first.images $priorCard
$after=Get-ChildItem -LiteralPath $directory -File -Recurse | Get-FileHash
if (Compare-Object $before $after -Property Path,Hash) {throw 'first draft changed'}
@($first.report,$second.report) | ConvertTo-Json -Depth 5 -Compress
