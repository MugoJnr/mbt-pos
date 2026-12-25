#Requires -Version 5.1
<#
Print the shop user's profile folders. Used when the installer is running as
SYSTEM (legacy update helper) or as an alternate administrator, so files and
shortcuts land in the cashier profile rather than the system profile.
#>
$ErrorActionPreference = 'Stop'

function Test-ShopData([string]$LocalAppData) {
    if (-not $LocalAppData) { return $false }
    $db = Join-Path $LocalAppData 'MugoByte\MBT POS\data\mbt_pos.db'
    return (Test-Path -LiteralPath $db)
}

$currentLocal = [Environment]::GetFolderPath('LocalApplicationData')
$currentProfile = $env:USERPROFILE
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$isSystem = ($sid -eq 'S-1-5-18') -or ($currentLocal -match '\\systemprofile\\')
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
$isElevated = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

$chosenProfile = $currentProfile
$chosenLocal = $currentLocal
$chosenRoaming = [Environment]::GetFolderPath('ApplicationData')

# SYSTEM, or an elevated alternate admin whose own profile has no shop DB,
# must resolve the cashier profile that actually holds mbt_pos.db.
if ($isSystem -or ($isElevated -and -not (Test-ShopData $currentLocal))) {
    $bestTime = [datetime]::MinValue
    $usersRoot = Join-Path $env:SystemDrive 'Users'
    Get-ChildItem -LiteralPath $usersRoot -Directory -ErrorAction SilentlyContinue | ForEach-Object {
        $name = $_.Name
        if ($name -in @('Public', 'Default', 'Default User', 'All Users')) { return }
        $local = Join-Path $_.FullName 'AppData\Local'
        if (-not (Test-ShopData $local)) { return }
        $db = Join-Path $local 'MugoByte\MBT POS\data\mbt_pos.db'
        $stamp = (Get-Item -LiteralPath $db).LastWriteTimeUtc
        if ($stamp -gt $bestTime) {
            $bestTime = $stamp
            $chosenProfile = $_.FullName
            $chosenLocal = $local
            $chosenRoaming = Join-Path $_.FullName 'AppData\Roaming'
        }
    }
}

Write-Output ("SHOP_PROFILE=" + $chosenProfile)
Write-Output ("SHOP_LOCALAPPDATA=" + $chosenLocal)
Write-Output ("SHOP_APPDATA=" + $chosenRoaming)
Write-Output ("SHOP_IS_SYSTEM=" + ($(if ($isSystem) { '1' } else { '0' })))
exit 0
