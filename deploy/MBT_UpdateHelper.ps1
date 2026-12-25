#Requires -Version 5.1
<#
.SYNOPSIS
  Least-privilege elevated helper for MBT POS unattended updates.

.DESCRIPTION
  Registered once by the NSIS installer as scheduled task "MBT_POS_UpdateHelper"
  (SYSTEM / Highest). The unprivileged POS app writes a job file, then runs:
    schtasks /Run /TN "MBT_POS_UpdateHelper"

  This script ONLY executes an MBT_POS_Setup*.exe with /S after:
    - copying it into an Administrators/SYSTEM-only stage folder,
    - matching the SHA-256 of that copy,
    - checking the offline release signature (deploy\update_pubkey.xml),
    - refusing anything not newer than the installed version.
  It never runs arbitrary commands from the job file.
#>
$ErrorActionPreference = 'Stop'
$TaskName = 'MBT_POS_UpdateHelper'
# This runs as SYSTEM, so $env:LOCALAPPDATA / $env:TEMP are the system
# profile, not the shop user's. Jobs live under ProgramData instead.
# The job file is written by the unprivileged app and is untrusted: every
# field is checked against the release signature below.
$ProgramDataRoot = Join-Path $env:ProgramData 'MugoByte\MBT POS'
$JobDir = Join-Path $ProgramDataRoot 'update_jobs'
$JobPath = Join-Path $JobDir 'update_job.json'
$ResultPath = Join-Path $JobDir 'update_job_result.json'
$StageDir = Join-Path $ProgramDataRoot 'helper_stage'
$PubKeyPath = Join-Path $PSScriptRoot 'update_pubkey.xml'
$LogPath = Join-Path $ProgramDataRoot 'mbt_update_helper.log'
$MessagePrefix = 'MBT-POS-UPDATE-V1'

function Write-MbtLog([string]$Message) {
    $line = '{0}  helper: {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    try { Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8 } catch {}
}

function Write-Result([hashtable]$Payload) {
    New-Item -ItemType Directory -Force -Path $JobDir | Out-Null
    ($Payload | ConvertTo-Json -Compress) | Set-Content -LiteralPath $ResultPath -Encoding UTF8
}

function Test-AllowedInstallerPath([string]$Path) {
    if (-not $Path) { return $false }
    $full = [System.IO.Path]::GetFullPath($Path)
    $name = [System.IO.Path]::GetFileName($full)
    if ($name -notmatch '^(?i)MBT_POS_Setup(_v[\d.]+)?\.exe$') { return $false }
    if ($full -match '[;&|<>`]') { return $false }

    $allowedRoots = @(
        [System.IO.Path]::GetFullPath((Join-Path $env:SystemDrive 'Users')),
        [System.IO.Path]::GetFullPath((Join-Path $env:ProgramData 'MugoByte\MBT POS\updates'))
    )
    foreach ($root in $allowedRoots) {
        if ($full.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $true
        }
    }
    return $false
}

function Get-FileSha256([string]$Path) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $fs = [System.IO.File]::OpenRead($Path)
        try {
            $hash = $sha.ComputeHash($fs)
            return ([System.BitConverter]::ToString($hash) -replace '-', '').ToLowerInvariant()
        } finally { $fs.Dispose() }
    } finally { $sha.Dispose() }
}

function Protect-StageDir {
    # Only SYSTEM and Administrators may touch the staged copy, so the file
    # that is hashed, signature-checked and run cannot be swapped by a user.
    New-Item -ItemType Directory -Force -Path $StageDir | Out-Null
    & icacls.exe $StageDir /inheritance:r /grant:r '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls failed: $LASTEXITCODE" }
}

function Test-ReleaseSignature([string]$Ver, [string]$Sha, [string]$SigB64) {
    if (-not (Test-Path -LiteralPath $PubKeyPath)) { return 'no_pinned_key' }
    try { $sig = [System.Convert]::FromBase64String(($SigB64 -replace '\s', '')) } catch { return 'bad_signature_encoding' }
    if (-not $sig -or $sig.Length -lt 256) { return 'missing_signature' }
    $msg = [System.Text.Encoding]::ASCII.GetBytes("$MessagePrefix`n$Ver`n$Sha`n")
    $rsa = New-Object System.Security.Cryptography.RSACryptoServiceProvider
    try {
        $rsa.FromXmlString((Get-Content -LiteralPath $PubKeyPath -Raw -Encoding ASCII))
        if ($rsa.KeySize -lt 3072) { return 'weak_pinned_key' }
        if ($rsa.VerifyData($msg, 'SHA256', $sig)) { return 'ok' }
        return 'bad_signature'
    } catch {
        return 'signature_check_error'
    } finally { $rsa.Dispose() }
}

function Get-InstalledVersion {
    try {
        $hkcu = [string](Get-ItemProperty -LiteralPath 'HKCU:\Software\MugoByte\MBT POS' -Name Version -ErrorAction Stop).Version
        if ($hkcu) { return $hkcu }
    } catch {}
    try {
        return [string](Get-ItemProperty -LiteralPath 'HKLM:\Software\MugoByte\MBT POS' -Name Version -ErrorAction Stop).Version
    } catch { return '' }
}

function Test-NewerVersion([string]$New, [string]$Old) {
    if (-not $Old) { return $true }
    try { return ([version]$New) -gt ([version]$Old) } catch { return $false }
}

Write-MbtLog 'started'
if (-not (Test-Path -LiteralPath $JobPath)) {
    Write-MbtLog 'no job file'
    Write-Result @{ ok = $false; exit_code = 2; error = 'missing_job'; request_id = '' }
    exit 2
}

try {
    $job = Get-Content -LiteralPath $JobPath -Raw -Encoding UTF8 | ConvertFrom-Json
} catch {
    Write-MbtLog "invalid job json: $_"
    Write-Result @{ ok = $false; exit_code = 3; error = 'invalid_job'; request_id = '' }
    exit 3
}

$requestId = [string]($job.request_id)
$installer = [string]($job.installer_path)
$expected = ([string]($job.sha256)).Trim().ToLowerInvariant() -replace '^sha256:', '' -replace '\s', ''
$version = ([string]($job.version)).Trim() -replace '^v', ''
$signature = [string]($job.signature)

if (-not $expected -or $expected.Length -ne 64 -or $expected -notmatch '^[0-9a-f]{64}$') {
    Write-MbtLog 'missing or invalid checksum in job'
    Write-Result @{ ok = $false; exit_code = 4; error = 'missing_checksum'; request_id = $requestId; version = $version }
    exit 4
}

if (-not (Test-AllowedInstallerPath $installer)) {
    Write-MbtLog "refused path: $installer"
    Write-Result @{ ok = $false; exit_code = 5; error = 'path_refused'; request_id = $requestId; version = $version }
    exit 5
}

if (-not (Test-Path -LiteralPath $installer)) {
    Write-MbtLog "installer missing: $installer"
    Write-Result @{ ok = $false; exit_code = 6; error = 'installer_missing'; request_id = $requestId; version = $version }
    exit 6
}

if ($version -notmatch '^[0-9][0-9.]{0,31}$') {
    Write-MbtLog "refused version: $version"
    Write-Result @{ ok = $false; exit_code = 9; error = 'bad_version'; request_id = $requestId; version = $version }
    exit 9
}

$installed = Get-InstalledVersion
if (-not (Test-NewerVersion $version $installed)) {
    # A correctly signed old release is still a downgrade.
    Write-MbtLog "refused downgrade: job=$version installed=$installed"
    Write-Result @{ ok = $false; exit_code = 10; error = 'not_newer'; request_id = $requestId; version = $version }
    exit 10
}

$name = [System.IO.Path]::GetFileName([System.IO.Path]::GetFullPath($installer))
try {
    Protect-StageDir
    $staged = Join-Path $StageDir $name
    Copy-Item -LiteralPath $installer -Destination $staged -Force
} catch {
    Write-MbtLog "staging failed: $_"
    Write-Result @{ ok = $false; exit_code = 11; error = 'stage_failed'; request_id = $requestId; version = $version }
    exit 11
}

$actual = Get-FileSha256 $staged
if ($actual -ne $expected) {
    Write-MbtLog "checksum mismatch expected=$expected actual=$actual"
    Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
    Write-Result @{
        ok = $false; exit_code = 7; error = 'checksum_mismatch'
        request_id = $requestId; version = $version
        expected = $expected; actual = $actual
    }
    exit 7
}

$sigResult = Test-ReleaseSignature $version $actual $signature
if ($sigResult -ne 'ok') {
    Write-MbtLog "release signature refused: $sigResult"
    Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
    Write-Result @{ ok = $false; exit_code = 8; error = "signature_$sigResult"; request_id = $requestId; version = $version }
    exit 8
}

$installer = $staged
Write-MbtLog "running silent install v$version path=$installer"
try {
    $p = Start-Process -FilePath $installer -ArgumentList '/S' -Wait -PassThru
    $code = [int]$p.ExitCode
} catch {
    Write-MbtLog "Start-Process failed: $_"
    Write-Result @{ ok = $false; exit_code = 1; error = "$_"; request_id = $requestId; version = $version }
    exit 1
}

$ok = ($code -eq 0)
Write-MbtLog "installer exit=$code ok=$ok"
Write-Result @{
    ok = $ok
    exit_code = $code
    error = $(if ($ok) { '' } else { "installer_exit_$code" })
    request_id = $requestId
    version = $version
}

try { Remove-Item -LiteralPath $JobPath -Force -ErrorAction SilentlyContinue } catch {}
try { Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue } catch {}
if ($ok) { exit 0 } else { exit $code }
