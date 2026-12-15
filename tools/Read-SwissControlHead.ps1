#requires -Version 7.2
# Run in a fresh pwsh process for one installation. Only the two synthetic OSDs enter OSDReader.
param(
    [Parameter(Mandatory)][string] $MachineMaker,
    [Parameter(Mandatory)][string] $Images
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$reference = Get-Content -Raw -LiteralPath "$PSScriptRoot/../contracts/swiss/type-a-control.json" | ConvertFrom-Json
foreach ($lib in 'MachineCore.Math','MachineCore','Newtonsoft.Json') {
    [void][Reflection.Assembly]::LoadFrom((Join-Path $MachineMaker "MachineMaker_Data/Managed/$lib.dll"))
}

function Read-ControlVector($v) {
    return ,@($v.X, $v.Y, $v.Z)
}

$results = [ordered]@{}
foreach ($axis in 'AxisB','AxisX1') {
    $referenceImage = @($reference.images | Where-Object { $_.path -ceq "Images/$axis.osd" })
    $path = Join-Path $Images "$axis.osd"
    if ($referenceImage.Count -ne 1 -or (Get-Item -LiteralPath $path).Length -ne 2369) {
        throw "$axis control fixture missing or unexpected size"
    }
    $bytes = [IO.File]::ReadAllBytes($path)
    $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()
    if ($bytes.Length -ne 2369 -or $hash -cne $referenceImage[0].sha256) { throw "$axis control SHA-256" }
    $mesh = [Assets.Scripts.Model.OSD.OSDReader]::Read($bytes, [Threading.CancellationToken]::None).GetAwaiter().GetResult()
    if ($mesh.OGLVersion -ne 2 -or $mesh.Lines.Count -or $mesh.Vertices.Count -ne 72 -or
        $mesh.Normals.Count -ne 72 -or $mesh.SnapObjects.Count -ne 16 -or $mesh.GroupedIndicesByColor.Count -ne 2) {
        throw "$axis unexpected mesh counts"
    }
    $results[$axis] = [ordered]@{
        sha256 = $hash
        matrixRowMajor = @(foreach ($r in 0..3) { foreach ($c in 0..3) { $mesh.Matrix[$r,$c] } })
        vertices = @(foreach ($v in $mesh.Vertices) { Read-ControlVector $v })
        normals = @(foreach ($n in $mesh.Normals) { Read-ControlVector $n })
        groups = @(foreach ($pair in $mesh.GroupedIndicesByColor) {
            $color = $pair.Item1
            [ordered]@{ rgb = @($color.R, $color.G, $color.B); indices = @($pair.Item2) }
        })
        snaps = @(foreach ($snap in $mesh.SnapObjects) {
            [ordered]@{ position = Read-ControlVector $snap.Position; normal = Read-ControlVector $snap.Normal }
        })
    }
}
$results | ConvertTo-Json -Depth 7 -Compress
