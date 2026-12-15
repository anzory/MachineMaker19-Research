#requires -Version 7.0
param($Machine)

$toolBlocks = $Machine.GetToolsBlockNodes()
$blockNames = 'X1TurnBlockNode', 'BTools1BlockNode', 'BTools2BlockNode'
$blockRows = [System.Collections.Generic.List[object]]::new()
$holderRows = [System.Collections.Generic.List[object]]::new()

foreach ($blockName in $blockNames) {
    $block = $Machine.$blockName
    $blockType = $null
    $blockEnabled = $null
    $parentName = $null
    $parentType = $null
    $parentAddress = $null
    $childCount = 0
    $referenceCount = 0

    if ($null -ne $block) {
        $blockType = $block.GetType().FullName
        $blockEnabled = $block.Enabled
        foreach ($candidate in $toolBlocks) {
            if ([object]::ReferenceEquals($candidate, $block)) {
                $referenceCount++
            }
        }

        $parent = $block.GetParent()
        if ($null -ne $parent) {
            $parentName = $parent.Name
            $parentType = $parent.GetType().FullName
            if ($parent.PSObject.Properties['Address']) {
                $parentAddress = $parent.Address
            } elseif ($null -ne $parent.AxisParameters) {
                $parentAddress = $parent.AxisParameters.Address
            }
        }

        $children = $block.GetChilds()
        $childCount = $children.Count
        foreach ($child in $children) {
            $position = $child.Location.Value.Position
            $holderRows.Add([pscustomobject]@{
                Block = $blockName
                N = $child.PSObject.Properties['N']?.Value
                ToolNumber = $child.PSObject.Properties['ToolNumber']?.Value
                Type = $child.GetType().FullName
                ParentMatches = [object]::ReferenceEquals($child.GetParent(), $block)
                ConnectionType = [string]$child.GetIncomingConnectionType()
                X = $position.X
                Y = $position.Y
                Z = $position.Z
                Enabled = $child.PSObject.Properties['Enabled']?.Value
            })
        }
    }

    $blockRows.Add([pscustomobject]@{
        Block = $blockName
        Type = $blockType
        Enabled = $blockEnabled
        ParentName = $parentName
        ParentType = $parentType
        ParentAddress = $parentAddress
        ChildCount = $childCount
        ToolsBlockReferenceCount = $referenceCount
    })
}

[pscustomobject]@{
    SocketNodesCount = $Machine.GetSocketNodes().Count
    ToolWorkpieceSocketsDataCount = $Machine.ToolWorkpieceSocketsData.Count
    AllToolWorkpieceDataCount = $Machine.GetAllToolWorkpieceData().Count
    ToolsBlockNodesCount = $toolBlocks.Count
    Blocks = $blockRows.ToArray()
    Holders = $holderRows.ToArray()
}
