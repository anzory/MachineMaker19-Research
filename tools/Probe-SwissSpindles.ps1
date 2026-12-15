#requires -Version 7.0
# Private child of verify_swiss_spindles.py. Each profile accepts only pinned synthetic snapshots.
param([Parameter(Mandatory)][ValidateSet(19,20)][int]$Version, [switch]$AllNodes)
$ErrorActionPreference = 'Stop'
$job = [Console]::In.ReadToEnd() | ConvertFrom-Json -AsHashtable
$pins = @{
    X1='b99e0e05d3391e70b45264b753fa60a18a34aa1e3d66457e33fde86574212e7d'
    B='563b8cba4f47e6a46c0df4310357e3ded232f3afbca61beebeae4c9ef4a0763a'
    C1='f0bfa45f3e60d7e44fb7fe05251507ca8b73e8272b906a7b47ee5b62624708eb'
    C2='0ad2e3d523d0650dc7f7978508f004918bceabe8bdb0033b490582250541c9d5'
}
if ($AllNodes) {
    $pins += @{
        Base='dcc2600c3ccb300b905f368218667fef427057d9c6aebb7d8ab7861bd798fff8'
        Y1='d1a42519d4baa76320a01df5981d553960d77d361edbbe4bc48587caf692df27'
        Y2='8945aa069f2b821a8f3c1371bff89c35a7a7a13a937738cf517e67304bef6ff4'
        X2='44f75f3828924bf86af4b5ad68677cf45063497899efcbfbfe7c86f62e2b0e55'
        Z1='6b09ab9289f361ac970093749a03f13aa90cc97b8210c6d206f1d0cbcda9f9ce'
        Z2='867d571ee97ac0feac75d6fdcfc738933f7affc07b7130e8ee004e0f236928da'
    }
}
if ($job.Count -ne $pins.Count) { throw 'Unexpected snapshot count' }
$inputs = [IO.Directory]::CreateTempSubdirectory('SwissControl-').FullName
foreach ($key in $pins.Keys) {
    $data = [Convert]::FromBase64String($job[$key])
    if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($data)) -ne $pins[$key]) {
        throw "Unexpected snapshot on $key"
    }
    $name = if ($key -ceq 'Base') { 'Base.osd' } else { "Axis$key.osd" }
    $stream = [IO.File]::Open((Join-Path $inputs $name),'CreateNew','Write','None')
    try { $stream.Write($data,0,$data.Length) } finally { $stream.Dispose() }
}

$install = "$env:ProgramData\Sprut Technology\SprutCAM\Version $Version\MachineMaker"
$cam = "$env:ProgramFiles\Sprut Technology\SprutCAM $Version\Bin64\sc.exe"
$files = Join-Path $install 'MachineMaker_Data'
$settingsHash = (Get-FileHash -LiteralPath "$files/globalgamemanagers").Hash
$assemblyHash = (Get-FileHash -LiteralPath "$files/Managed/Assembly-CSharp.dll").Hash
$coreHash = (Get-FileHash -LiteralPath "$files/Managed/MachineCore.dll").Hash
$builds = Get-Content -Raw -LiteralPath "$PSScriptRoot/../contracts/layout/editor-builds.json" | ConvertFrom-Json
$build = @($builds | Where-Object {
    $_.globalManagersSha256 -eq $settingsHash -and $_.assemblySha256 -eq $assemblyHash -and
    $_.coreSha256 -eq $coreHash -and $_.isNightBuildVersion -is [bool]
})
if ($build.Count -ne 1) { throw 'Unreviewed editor build' }
& "$PSScriptRoot/Initialize-LayoutHost.ps1" -MachineMaker $install -CamExe $cam
$machine = [Assets.Scripts.Model.Mechanisms.SwissType2FBMachine]::new()
$machine.ProcessInitNodesAddressables([MM19LayoutHost]::Assembly.Mechanisms)
$variants = @($machine.GetTemplateTypes() | Where-Object { $_.Item2 -ceq 'Type A (X2 - Y)' })
if ($variants.Count -ne 1 -or !$machine.ChangeKinematicsByTemplateType($variants[0].Item1)) {
    throw 'Expected a unique Swiss Type A (X2 - Y)'
}
$probe = @{
    Machine=$machine; Folder=[IO.Directory]::CreateTempSubdirectory('SwissSpindles-').FullName
    Variant=$variants[0].Item2; Blocks='Main'; HolderPoses=$true; SocketPairs=$true
    Initial=45.25; Design=12.5; PairInputs=$inputs; SpindleBuild=$build[0]; AllNodes=$AllNodes
}
& "$PSScriptRoot/Probe-SwissXml.ps1" @probe | ConvertTo-Json -Depth 8 -Compress
