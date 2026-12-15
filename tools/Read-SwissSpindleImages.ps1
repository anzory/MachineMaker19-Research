#requires -Version 7.0
param(
    [Parameter(Mandatory)]$Machine,
    [Parameter(Mandatory)][string]$Folder,
    [switch]$AllNodes,
    [switch]$FinalAssembly
)

$ErrorActionPreference = 'Stop'

if ($FinalAssembly -and !$AllNodes) {
    throw '-FinalAssembly requires -AllNodes.'
}

if ($Machine -isnot [Assets.Scripts.Model.Mechanisms.SwissType2FBMachine] -or $Machine.Nodes.Count -ne 10) {
    throw 'Expected a loaded SwissType2FBMachine with 10 nodes.'
}

function Get-SwissNodeRole($node) {
    $role = [string]$Machine.GetNodeTypeByNode($node)
    if ($role -ceq 'Unknown') {
        $role = [string]$Machine.GetSTMAxisIdByAdditNode($node)
    }
    return $role
}

function Assert-SwissChain($node, [string[]]$roles) {
    foreach ($role in $roles) {
        if ($null -eq $node -or (Get-SwissNodeRole $node) -cne $role) {
            throw "Unexpected $role in chain $($roles -join ' <- ')."
        }
        if ($role -ceq 'Base' -and ![object]::ReferenceEquals($node, $Machine.BaseNode)) {
            throw 'Chain does not reach the machine base.'
        }
        $node = $node.GetParent()
    }
    if ($null -ne $node) { throw 'The machine base has a parent.' }
}

function Read-SwissMatrix($matrix) {
    $values = [double[]]::new(16)
    foreach ($row in 0..3) {
        foreach ($column in 0..3) {
            $values[4 * $row + $column] = [double]$matrix[$row, $column]
        }
    }
    return ,$values
}

$connections = [ordered]@{ X1 = 'Linear'; B = 'Rotary'; C1 = 'Rotary'; C2 = 'Rotary' }
if ($AllNodes) {
    $connections.Add('Base', 'Unset')
    $connections.Add('Y1', 'Linear')
    $connections.Add('Y2', $null)
    $connections.Add('X2', 'Linear')
    $connections.Add('Z1', 'Linear')
    $connections.Add('Z2', 'Linear')
}
if ($FinalAssembly) {
    $connections['Y2'] = 'Linear'
}
$axisNodes = @{}
foreach ($node in $Machine.Nodes) {
    $role = Get-SwissNodeRole $node
    $file = $node.VisualModel.FileName
    if ($role -cnotin $connections.Keys) {
        if ($file) { throw "Unexpected visual model on $role." }
        continue
    }
    if ($axisNodes.ContainsKey($role)) { throw "Duplicate image node for $role." }
    $axisNodes[$role] = $node
}

if ($axisNodes.Count -ne $connections.Count) {
    $missingRoles = $connections.Keys | Where-Object { !$axisNodes.ContainsKey($_) }
    throw "Missing image nodes: $($missingRoles -join ', ')."
}
Assert-SwissChain $axisNodes.B @('B', 'X1', 'Y1', 'Base')
Assert-SwissChain $Machine.MainSpindle @('MainSpindle', 'C1', 'Z1', 'Base')
Assert-SwissChain $Machine.SubSpindle @('SubSpindle', 'C2', 'Z2', 'X2', 'Base')
if (![object]::ReferenceEquals($axisNodes.B.GetParent(), $axisNodes.X1) -or
    ![object]::ReferenceEquals($Machine.MainSpindle.GetParent(), $axisNodes.C1) -or
    ![object]::ReferenceEquals($Machine.SubSpindle.GetParent(), $axisNodes.C2)) {
    throw 'Unexpected axis identity in the restored chains.'
}
if ($AllNodes) {
    Assert-SwissChain $axisNodes.Base @('Base')
    Assert-SwissChain $axisNodes.Y2 @('Y2', 'Base')
    if (![object]::ReferenceEquals($axisNodes.X1.GetParent(), $axisNodes.Y1) -or
        ![object]::ReferenceEquals($axisNodes.C1.GetParent(), $axisNodes.Z1) -or
        ![object]::ReferenceEquals($axisNodes.C2.GetParent(), $axisNodes.Z2) -or
        ![object]::ReferenceEquals($axisNodes.Z2.GetParent(), $axisNodes.X2)) {
        throw 'Unexpected image node identity in the restored chains.'
    }
}
foreach ($spindle in @($Machine.MainSpindle, $Machine.SubSpindle)) {
    if ($spindle.GetIncomingConnectionType() -ne 'Fixed' -or $spindle.VisualModel.FileName) {
        throw "Unexpected connection or visual model on $(Get-SwissNodeRole $spindle)."
    }
}

$images = Join-Path $Folder 'Images'
$osd = [Assets.Scripts.Model.OSD.OSDReader]
$models = [ordered]@{}
foreach ($role in $connections.Keys) {
    $node = $axisNodes[$role]
    $connection = [string]$node.GetIncomingConnectionType()
    if ($null -ne $connections[$role] -and $connection -cne $connections[$role]) {
        throw "Unexpected connection on $role."
    }

    $file = $node.VisualModel.FileName
    $imageName = if ($role -ceq 'Base') { 'Base.osd' } else { "Axis$role.osd" }
    $expectedFile = Join-Path $images $imageName
    if ($file -cne $expectedFile -or ![IO.File]::Exists($file)) {
        throw "Unexpected or missing image path for $role. Expected $expectedFile."
    }
    $bytes = [IO.File]::ReadAllBytes($file)
    $expectedSnaps = 3
    if ($FinalAssembly) {
        $expectedLength = 701
        if ($role -ceq 'B') {
            $expectedLength = 523
            $expectedSnaps = 1
        }
        if ($bytes.Length -ne $expectedLength) {
            throw "Expected $expectedLength bytes in the image for $role, got $($bytes.Length)."
        }
    }
    $mesh = $osd::Read($bytes, [Threading.CancellationToken]::None).GetAwaiter().GetResult()
    if ($mesh.OGLVersion -ne 2 -or !$mesh.GroupedIndicesByColor.Count -or
        $mesh.Vertices.Count -ne 12 -or $mesh.SnapObjects.Count -ne $expectedSnaps) {
        throw "Expected an OGL 2 surface with 12 vertices and $expectedSnaps snap objects on $role."
    }

    $parent = $node.GetParent()
    $model = [ordered]@{
        parentRole = if ($null -ne $parent) { Get-SwissNodeRole $parent } else { $null }
        connection = $connection
        localMatrixRowMajor = Read-SwissMatrix ($osd::GetMatrixFromOSD($file))
        visualAfterXmlLoad = Read-SwissMatrix $node.VisualModel.Location.MatrixD
        vertices = $mesh.Vertices.Count
        snaps = $mesh.SnapObjects.Count
        sha256 = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
    }
    if ($AllNodes) {
        $model['nodeLocalRowMajor'] = Read-SwissMatrix $node.Location.MatrixD
        $model['nodeWorldRowMajor'] = Read-SwissMatrix ($Machine.GetNodeRealWorldD($node, $null))
    }
    $models[$role] = [pscustomobject]$model
}

[pscustomobject]$models
