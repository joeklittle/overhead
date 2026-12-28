# Builds dist\overhead-core.exe with the C++ compiler of Visual Studio 2022.
# Only files that changed are compiled, side by side. The same source and the same
# compiler always give the same program, bit for bit.
param([switch]$All)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$find = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$studio = if (Test-Path $find) { & $find -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath }
$vc = "$studio\VC\Auxiliary\Build\vcvars64.bat"
$env:PATH += ";$(Split-Path $find)"  # it looks for vswhere there, and complains otherwise
if (-not $studio -or -not (Test-Path $vc)) { throw 'Visual Studio 2022, or its Build Tools, with the C++ tools is needed to build the engine.' }
New-Item -ItemType Directory -Force "$root\build", "$root\dist" | Out-Null

# Where the compiler finds its files. Nothing else from the environment is saved: it can hold passwords and keys.
$envFile = "$root\build\compiler.txt"
if (-not (Test-Path $envFile)) { cmd /c "`"$vc`" >nul && set" | Where-Object { $_ -match '^(INCLUDE|LIB|LIBPATH|PATH)=' } | Set-Content $envFile }
Get-Content $envFile | ForEach-Object { $name, $value = $_ -split '=', 2; Set-Item "env:$name" $value }

$common = '/nologo', '/std:c++20', '/O2', '/EHsc', '/W4', '/permissive-', '/MT', '/utf-8', '/Brepro', '/DNOMINMAX', '/DUNICODE', '/D_UNICODE'
$extra = @{ engine = @('/arch:AVX2', '/fp:fast') }
$headers = (Get-ChildItem "$root\core\*.h" | Measure-Object LastWriteTime -Maximum).Maximum
$jobs = foreach ($src in Get-ChildItem "$root\core\*.cpp") {
    $obj = "$root\build\$($src.BaseName).obj"
    $stamp = if (Test-Path $obj) { (Get-Item $obj).LastWriteTime } else { [datetime]::MinValue }
    $needsHeaders = $src.BaseName -ne 'spatialformat'
    if ($All -or $stamp -lt $src.LastWriteTime -or ($needsHeaders -and $stamp -lt $headers)) {
        $flags = $common + @($extra[$src.BaseName] | Where-Object { $_ }) + "/Fo$obj", '/c', $src.FullName
        $log = "$root\build\$($src.BaseName).log"
        $quoted = $flags | ForEach-Object { "`"$_`"" }
        $proc = Start-Process cl.exe -ArgumentList $quoted -NoNewWindow -PassThru -RedirectStandardOutput $log
        $null = $proc.Handle  # asked for at once: PowerShell 5.1 forgets the exit code of a program that has ended before
        [pscustomobject]@{ Log = $log; Proc = $proc }
    }
}
$bad = $false
foreach ($j in $jobs) {
    $j.Proc.WaitForExit()
    if ($j.Proc.ExitCode -ne 0) { $bad = $true }
    Get-Content $j.Log | Where-Object { $_ -match 'error|warning' } | Select-Object -First 15 | ForEach-Object { $_.Replace("$root\", '') }
}
if ($bad) { exit 1 }
$objs = Get-ChildItem "$root\core\*.cpp" | ForEach-Object { "$root\build\$($_.BaseName).obj" }
& link.exe /nologo /Brepro /DEPENDENTLOADFLAG:0x800 "/OUT:$root\dist\overhead-core.exe" $objs ole32.lib avrt.lib windowsapp.lib user32.lib mmdevapi.lib
if ($LASTEXITCODE) { exit 1 }
"built dist\overhead-core.exe ({0:N0} KB)" -f ((Get-Item "$root\dist\overhead-core.exe").Length / 1KB)
