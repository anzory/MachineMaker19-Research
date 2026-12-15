#requires -Version 7.0
param($Machine)

$ErrorActionPreference = 'Stop'

if ($Machine -isnot [Assets.Scripts.Model.Mechanisms.SwissType2FBMachine]) {
    throw 'Expected a loaded SwissType2FBMachine.'
}

$x1 = $Machine.GetNodeByNodeType([Assets.Scripts.Model.Mechanisms.SwissTypeMachine+STM_NodeType]::X1)
$axis = $Machine.GetNodeByNodeType([Assets.Scripts.Model.Mechanisms.SwissTypeMachine+STM_NodeType]::B)
if ($null -eq $x1 -or $null -eq $axis -or ![object]::ReferenceEquals($axis.GetParent(), $x1)) {
    throw 'Expected B directly under X1.'
}
$joint = $axis.GetIncomingMovableConnection()
if ($null -eq $joint) {
    throw 'Expected a movable connection for B.'
}

function Get-SwissHolder($block, $parent, [int]$number) {
    if ($null -eq $block -or ![object]::ReferenceEquals($block.GetParent(), $parent)) {
        throw "Unexpected block parent for holder $number."
    }

    $holders = @($block.GetChilds() | Where-Object {
        $_ -is [Assets.Scripts.Model.MachineNodeType.ToolHolderNode] -and $_.N -eq $number
    })
    if ($holders.Count -ne 1) {
        throw "Expected exactly one ToolHolderNode numbered $number in $($block.Name)."
    }
    $holder = $holders[0]
    if (![object]::ReferenceEquals($holder.GetParent(), $block) -or
        $holder.GetIncomingConnectionType() -ne 'Fixed' -or !$holder.Enabled) {
        throw "Expected enabled holder $number fixed directly to $($block.Name)."
    }

    $position = $holder.Location.Value.Position
    if ($position.X -ne 1 -or $position.Y -ne 2 -or $position.Z -ne 3) {
        throw "Expected local position [1, 2, 3] for holder $number."
    }
    return $holder
}

$turnBlock = $Machine.X1TurnBlockNode
$axialBlock = $Machine.BTools1BlockNode
$turn = Get-SwissHolder $turnBlock $x1 7
$axial = Get-SwissHolder $axialBlock $axis 11
$basis = $Machine.GetNodeRealWorldD($x1, $null)

function Get-X1Matrix($node) {
    $world = $Machine.GetNodeRealWorldD($node, $null)
    $matrix = [double[]]::new(16)
    # Apply the inverse rigid transform of X1 to the node's world pose.
    foreach ($row in 0..2) {
        foreach ($column in 0..3) {
            $sum = 0.0
            foreach ($k in 0..2) {
                $entry = $world[$k, $column]
                if ($column -eq 3) {
                    $entry -= $basis[$k, 3]
                }
                $sum += $basis[$k, $row] * $entry
            }
            $matrix[4 * $row + $column] = $sum
        }
    }
    $matrix[15] = 1.0
    return ,$matrix
}

$center = $axis.Location.Value.Position
[pscustomobject]@{
    axisB        = Get-X1Matrix $axis
    lathe7       = Get-X1Matrix $turn
    axial11      = Get-X1Matrix $axial
    initialDeg   = [double]$joint.Home
    designDeg    = [double]$joint.DesignTimeValue
    centerInX1Mm = [double[]]@($center.X, $center.Y, $center.Z)
    thicknessMm  = [double]$Machine.AxialToolsThickness
    minDeg       = [double]$joint.Min
    maxDeg       = [double]$joint.Max
    control      = [string]$axis.AxisParameters.Control
    turnEnabled  = [bool]$turnBlock.Enabled
    axialEnabled = [bool]$axialBlock.Enabled
}
