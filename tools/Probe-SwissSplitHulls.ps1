#requires -Version 7.0
# Private child of verify_swiss_split_hulls.py. Operates on a freshly generated synthetic copy only.
param([Parameter(Mandatory)][string]$JobFile)
$ErrorActionPreference = 'Stop'
$job = Get-Content -Raw -LiteralPath $JobFile | ConvertFrom-Json
$obj = $job.assembly
$chReport = $job.hulls
$xml = $obj.xmlPath
$dest = $chReport.outputPath
$tools = $PSScriptRoot
$install = "$env:ProgramData\Sprut Technology\SprutCAM\Version 19\MachineMaker"
$bin = "$env:ProgramFiles\Sprut Technology\SprutCAM 19\Bin64"
if ($obj.id -cnotmatch '\AMM_[a-f0-9]{32}\z' -or
    $chReport.rows.Count -ne 10 -or
    (Get-FileHash -LiteralPath $xml).Hash -ne $chReport.sourceXmlSha256 -or
    (Get-FileHash "$install/MachineMaker_Data/Managed/MachineCore.dll").Hash -ne
    'ee2cac92812e484efb5fd934864408ce7fcedd44538d717203b4037910797a48') { throw 'Unexpected input' }
$new=Join-Path $dest ($obj.id+'.xml')
if(Test-Path -LiteralPath $new){throw 'exists'}
& "$tools/Initialize-LayoutHost.ps1" -MachineMaker $install -CamExe "$bin/sc.exe"
$reader=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeDeserializer]
$writer=[Assets.Scripts.Serialization.MachineScheme.MachineSchemeSerializer]
$doc=[xml]::new()
$doc.XmlResolver=$null
$doc.Load($xml)
if(!$writer::CheckSchemeContentHash($doc)){throw 'hash'}
foreach($row in $chReport.rows){
  $node=$doc.SelectNodes("//ImageFile[@DefaultValue='$($row.osdReference)']")
  if ($node.Count -ne 1 -or $node[0].ParentNode.LocalName -cne $row.parentId -or $node[0].HasAttribute('CHFileName')){throw 'unknown reference'}
  if ((Get-FileHash -LiteralPath $row.osdPath).Hash -ne $row.osdSha256 -or (Get-FileHash -LiteralPath $row.chPath).Hash -ne $row.chSha256){throw 'image hash'}
  $node[0].SetAttribute('CHFileName',$row.chReference)
}
# The 19 and 20 Swiss defaults send Z2 to 200 mm, beyond this fixture's +20 mm limit.
# Use the tested separated pose for this synthetic package only.
$machineElement = $doc.SelectSingleNode("/SCCollection/SCType[@Type='SwissLathe2ChannelTemplate']")
if ($machineElement.SelectSingleNode('ToolChangeMachineState')) { throw 'Existing tool change state' }
$change = $doc.CreateElement('ToolChangeMachineState')
$change.SetAttribute('DefaultValue', 'X1(0) Z1(-100) Z2(0)')
[void]$machineElement.AppendChild($change)
$items=$reader::LoadSCCollectionItemsFromPath($doc,$false)
if($items.Count -ne 2 -or $items[1].Id -ne 'SchemeContentHash'){throw 'unexpected items'}
# SaveToPath writes the checksum itself. Keep exactly one machine item and its explicit Enabled flag.
$items.RemoveAt(1)
[void]$items[0].SetAttributeValue([Assets.Scripts.Model.MachineScheme.SCTypeAttribute]::Enabled,'True')
if(!$writer::SaveToPath($items,$new)){throw 'save'}
$check=[xml]::new()
$check.Load($new)
if(!$writer::CheckSchemeContentHash($check)){throw 'roundtrip'}
if ($check.SelectNodes('//SCType[@ID="SchemeContentHash"]').Count -ne 1 -or
    $check.SelectNodes('//ImageFile[@CHFileName]').Count -ne 10 -or
    $doc.SelectSingleNode('/SCCollection/SCType').OuterXml -cne
    $check.SelectSingleNode('/SCCollection/SCType').OuterXml) { throw 'Unexpected serialization change' }
$swiss = [Assets.Scripts.Serialization.MachineScheme.MachineSchemeData.SwissTypeMachineData]
$ext = [Assets.Scripts.Model.MachineScheme.SCTypeExtensions]
$load=[MM19LayoutHost]::LoadSession
$load.Start()
$load.SetSCCollectionItems($reader::LoadSCCollectionItemsFromPath($new),$new)
$machines=$swiss::LoadSwissTypeMachineFromXML($load).GetAwaiter().GetResult()
if ($machines.Count -ne 1 -or $machines[0].Nodes.Count -ne 10 -or
    $ext::GetChildByType($load.MachineCollectionItem,'GUID').DefaultValue -cne $obj.guid -or
    $ext::GetChildByType($load.MachineCollectionItem,'Name').DefaultValue -cne $obj.id) {throw 'unmatched identity'}
$m=$machines[0]
$nodes=@{}
function Read-NodeRole($node){
 if($null -eq $node){return $null}
 $r=[string]$m.GetNodeTypeByNode($node)
 if($r -eq 'Unknown'){return [string]$m.GetSTMAxisIdByAdditNode($node)}
 return $r
}
function Read-MatrixValues($mat){foreach($i in 0..3){foreach($k in 0..3){[double]$mat[$i,$k]}}}
$parsed=foreach($node in $m.Nodes){
 $role=Read-NodeRole $node
 $nodes.Add($role,$node)
 $stem=if($role -eq 'Base'){'Base'}else{'Axis'+$role}
 $f=$node.VisualModel.FileName
 $c=$node.VisualModel.CHFileName
 if($f -cne (Join-Path $dest "Images/$stem.osd") -or $c -cne (Join-Path $dest "Images/$stem.ch")){throw "wrong link $role $f $c"}
 $osd=[Assets.Scripts.Model.OSD.OSDReader]::Read([IO.File]::ReadAllBytes($f),[Threading.CancellationToken]::None).GetAwaiter().GetResult()
 $hulls=[MachineCore.Helpers.Readers.CHFileReader]::LoadCHFile($c)
 $v=0;$t=0
 foreach ($part in $hulls.ConvexHulls){$v+=$part.Vertices.Count;$t+=$part.Triangles.Count/3}
 $j=$node.GetIncomingMovableConnection()
 $param=$node.AxisParameters
 [pscustomobject]@{role=$role;parent=Read-NodeRole $node.GetParent();connection=[string]$node.GetIncomingConnectionType()
  vertices=$osd.Vertices.Count;osdVersion=$osd.OGLVersion;snaps=$osd.SnapObjects.Count;chVersion=$hulls.CHFileVersion;chMode=[int]$hulls.PresetMode
  chCount=$hulls.ConvexHulls.Count;chVertices=$v;chTriangles=$t
  axis=$param.Address;control=[string]$param.Control;inverted=$j.IsInverted;limitsEnabled=$j.IsLimitsEnabled;min=$j.Min;max=$j.Max;home=$j.Home;design=$j.DesignTimeValue;scale=$param.Scale
  osdMatrix=@(Read-MatrixValues ([Assets.Scripts.Model.OSD.OSDReader]::GetMatrixFromOSD($f)))
  matrix=@(Read-MatrixValues $node.VisualModel.Location.MatrixD);world=@(Read-MatrixValues ($m.GetNodeRealWorldD($node,$null)))}
}
$targets=$nodes.Clone()
$targets.Add('MainSpindle',$m.MainSpindle)
$targets.Add('SubSpindle',$m.SubSpindle)
foreach($spec in @(@{block=$m.X1TurnBlockNode;n=7;parent='X1'},@{block=$m.BTools1BlockNode;n=11;parent='B'})){
 $holders=@($spec.block.GetChilds() |Where-Object { $_ -is [Assets.Scripts.Model.MachineNodeType.ToolHolderNode] -and $_.N -eq $spec.n })
 if($holders.Count -ne 1 -or !$holders[0].Enabled -or ![object]::ReferenceEquals($spec.block.GetParent(),$nodes[$spec.parent])){throw "wrong socket $($spec.n)"}
 $targets.Add("Tool$($spec.n)",$holders[0])
}
$values=@{}
$selector=[Func[Assets.Scripts.Model.MachineNode,Nullable[double]]]{param($current)
 $code=[string]$current.AxisParameters.Address
 if($values.ContainsKey($code)){return [double]$values[$code]}
 return $null
}
$cases=[ordered]@{Home=@{};Separated=@{Z1=-100;Y2=0};Contact=@{Z1=-100;Y2=26};Overlap=@{Z1=-100;Y2=30}}
foreach($row in $obj.headAuditArguments.expectedAxes){
 foreach($bound in 'min','max'){
  $cases.Add(($row.role+'_'+$bound),@{($row.role)=$row.$bound})
 }
}
$cases.Add('Combined',@{X1=-37;Y1=25;Z1=-71;X2=10;Y2=15;Z2=12;B=30;C1=51;C2=-70})
$motions=foreach($key in $cases.Keys){
 $values=$cases[$key]
 $poses=@{}
 foreach($role in $targets.Keys){
  $poses[$role]=@(Read-MatrixValues ($m.GetNodeRealWorldD($targets[$role],$selector)))
 }
 [pscustomobject]@{name=$key;position=$values;poses=$poses}
}
[pscustomobject]@{
    xmlSha256 = (Get-FileHash -LiteralPath $new).Hash.ToLowerInvariant()
    nodes = @($parsed)
    cases = @($motions)
} | ConvertTo-Json -Depth 8 -Compress
