[CmdletBinding()]
param(
    [switch]$Offline,
    [switch]$Install,
    [switch]$Verify
)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    & ./native/build.ps1
    $project = Join-Path $PSScriptRoot 'desktop/Mygit.csproj'
    $publish = Join-Path $PSScriptRoot 'desktop/artifacts/publish'
    $argsRestore = @()
    if ($Offline) {
        $packages = $env:NUGET_PACKAGES
        if (!$packages) { $packages = Join-Path $HOME '.nuget/packages' }
        $argsRestore += @('--source', $packages, '-p:NuGetAudit=false')
    }
    dotnet restore $project @argsRestore
    if ($LASTEXITCODE) { throw 'Restore failed.' }
    dotnet publish $project --no-restore -c Release -p:UseSharedCompilation=false -o $publish
    if ($LASTEXITCODE) { throw 'Publish failed.' }
    $exe = Join-Path $publish 'mygit_client.exe'
    if ($Verify) {
        $checks = Join-Path $PSScriptRoot 'tests/VerifyClient.csproj'
        dotnet restore $checks @argsRestore
        if ($LASTEXITCODE) { throw 'Test restore failed.' }
        dotnet run --project $checks -c Release --no-restore -p:UseSharedCompilation=false -- $exe
        if ($LASTEXITCODE) { throw 'Client verification failed.' }
    }
    if ($Install) {
        $dest = Join-Path $PSScriptRoot 'mygit_client.exe'
        $staged = Join-Path $publish ('install-' + [Guid]::NewGuid().ToString('N') + '.tmp')
        [IO.File]::Copy($exe, $staged)
        if ([IO.File]::Exists($dest)) {
            $backup = Join-Path $PSScriptRoot ('mygit_client.' + (Get-Date -Format 'yyyyMMdd-HHmmss-ffff') + '.bak')
            [IO.File]::Replace($staged, $dest, $backup)
            Write-Host "Backup: $backup"
        } else {
            [IO.File]::Move($staged, $dest)
        }
        $exe = $dest
    }
    Write-Host "Ready: $exe"
} finally {
    Pop-Location
}
