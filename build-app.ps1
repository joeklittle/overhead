# Builds dist\Overhead.exe (the app) and dist\overhead-cli.exe (the same converter
# without a window) with the C# compiler of Visual Studio 2022. They run on the .NET
# Framework 4.8 that is part of Windows, so there is nothing to install. The same source
# always gives the same programs, bit for bit. The encoder for DTS:X is not built here.
# If it is in the folder harlettizer, it is copied from there as it was downloaded.
param([switch]$CliOnly)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$find = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$studio = if (Test-Path $find) { & $find -latest -products '*' -requires Microsoft.VisualStudio.Component.Roslyn.Compiler -property installationPath }
$csc = "$studio\MSBuild\Current\Bin\Roslyn\csc.exe"
$net = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
if (-not $studio -or -not (Test-Path $csc)) { throw 'Visual Studio 2022, or its Build Tools, is needed to build the app.' }
New-Item -ItemType Directory -Force "$root\dist" | Out-Null
$common = '/nologo', '/noconfig', '/nostdlib+', '/optimize+', '/deterministic+', '/platform:x64', '/langversion:latest', '/warn:4', '/nowarn:1701,1702',
    "/r:$net\mscorlib.dll", "/r:$net\System.dll", "/r:$net\System.Core.dll", "/r:$net\System.Web.Extensions.dll", "/win32manifest:$root\app\app.manifest"
$shared = 'About', 'Tools', 'Media', 'Jobs', 'Encoder', 'Convert', 'Program' | ForEach-Object { "$root\app\$_.cs" }

& $csc @common /target:exe /define:CLI "/out:$root\dist\overhead-cli.exe" @shared
if ($LASTEXITCODE) { exit 1 }
Copy-Item "$root\app\app.config" "$root\dist\overhead-cli.exe.config"
Copy-Item -Recurse -Force "$root\harlettizer" "$root\dist"
if (-not $CliOnly) {
    & $csc @common /target:winexe "/out:$root\dist\Overhead.exe" "/win32icon:$root\app\Overhead.ico" `
        "/r:$net\System.Xml.dll" "/r:$net\System.Xaml.dll" "/r:$net\WPF\WindowsBase.dll" "/r:$net\WPF\PresentationCore.dll" "/r:$net\WPF\PresentationFramework.dll" `
        "/resource:$root\app\Window.xaml,Window.xaml" "/resource:$root\app\Limits.txt,Limits.txt" "/resource:$root\app\Overhead.ico,Overhead.ico" @shared "$root\app\Live.cs" "$root\app\Main.cs"
    if ($LASTEXITCODE) { exit 1 }
    Copy-Item "$root\app\app.config" "$root\dist\Overhead.exe.config"
}
'built: ' + ((Get-ChildItem "$root\dist\*.exe" | ForEach-Object { '{0} ({1:N0} KB)' -f $_.Name, ($_.Length / 1KB) }) -join ', ')
