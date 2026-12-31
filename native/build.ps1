$ErrorActionPreference = 'Stop'
$vs = & (Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe') -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
& (Join-Path $vs 'Common7/Tools/Launch-VsDevShell.ps1') -Arch amd64 -HostArch amd64 -SkipAutomaticLocation
$output = Join-Path $PSScriptRoot 'out'
New-Item -ItemType Directory -Path $output -Force | Out-Null
Push-Location -LiteralPath $output
$savedTmp = $env:TMP
$savedTemp = $env:TEMP
try {
    $env:TMP=$output
    $env:TEMP=$output
    $api = Select-String -Path ../native.cpp -Pattern '^API .+ __stdcall (\w+)\(' | ForEach-Object { $_.Matches[0].Groups[1].Value }
    $crt='RtlCaptureContext RtlLookupFunctionEntry RtlVirtualUnwind UnhandledExceptionFilter SetUnhandledExceptionFilter GetCurrentProcess TerminateProcess IsProcessorFeaturePresent GetSystemTimeAsFileTime GetCurrentThreadId GetCurrentProcessId QueryPerformanceCounter GetTickCount64'.Split(' ')
    @('LIBRARY KERNEL32.dll','EXPORTS') + $crt + @($api | Where-Object {$_ -notlike 'BCrypt*'}) | Set-Content -LiteralPath sysapi.def -Encoding ascii
    @('LIBRARY BCRYPT.dll','EXPORTS') + @($api | Where-Object {$_ -like 'BCrypt*'}) | Set-Content -LiteralPath provider.def -Encoding ascii
    lib.exe /nologo /machine:x64 /def:sysapi.def /out:sysapi.lib
    if ($LASTEXITCODE) {throw 'system imports failed'}
    lib.exe /nologo /machine:x64 /def:provider.def /out:provider.lib
    if ($LASTEXITCODE) {throw 'provider imports failed'}
    cl.exe /nologo /std:c++17 /utf-8 /O2 /W4 /c ../native.cpp
    if ($LASTEXITCODE) {throw 'compile failed'}
    link.exe /nologo /dll /entry:NativeInit /nodefaultlib /out:MygitTransfer.dll native.obj sysapi.lib provider.lib libvcruntime.lib libcmt.lib
    if ($LASTEXITCODE) {throw 'link failed'}
} finally {
    $env:TMP=$savedTmp
    $env:TEMP=$savedTemp
    Pop-Location
}
