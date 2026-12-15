#requires -Version 7.0
param(
    [string] $MachineMaker = "$env:ProgramData\Sprut Technology\SprutCAM\Version 19\MachineMaker",
    [string] $CamExe = "$env:ProgramFiles\Sprut Technology\SprutCAM 19\Bin64\sc.exe"
)
$ErrorActionPreference = 'Stop'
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
