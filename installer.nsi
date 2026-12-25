; MBT POS - NSIS Installer Script
; MugoByte Technologies | mugobyte.com
; Builds a professional Windows installer from dist\MBT_POS\
;
; Installation modes (automatic - user never chooses):
;   NEW     - no existing MBT_POS.exe -> install files -> first launch runs Setup Wizard
;   UPGRADE - existing install found -> backup AppData DB -> update files -> preserve
;             settings/license (AppData) -> launch POS (wizard skipped)
;
; Per-user install (3.1.121): RequestExecutionLevel user, files go to
; %LOCALAPPDATA%\Programs\MugoByte\MBT POS. Shop data stays in
; %LOCALAPPDATA%\MugoByte\MBT POS. A leftover Program Files install is
; upgraded in place only when this setup is already elevated (legacy helper).

;=============================================================================
; General Settings
;=============================================================================
!define APP_VERSION "3.1.121"
!define APP_VERSION_QUAD "3.1.121.0"
Unicode True
Name "MBT POS"
OutFile "dist\MBT_POS_Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\MugoByte\MBT POS"
InstallDirRegKey HKCU "Software\MugoByte\MBT POS" "InstallDir"
RequestExecutionLevel user
SetCompressor /SOLID lzma
BrandingText "MugoByte Technologies | mugobyte.com"

Var IsUpgrade
Var InstallMode
Var LicenseMachineDir
Var ShopLocalAppData
Var ShopProfile
Var ShopAppData
Var IsElevated
Var MachineDir

;=============================================================================
; Modern UI
;=============================================================================
!include "MUI2.nsh"
!include "WinVer.nsh"
!include "x64.nsh"
!include "LogicLib.nsh"
!include "FileFunc.nsh"

; Soft install: skip abort confirmation MessageBox
;!define MUI_ABORTWARNING
!define MUI_ICON "assets\mbt_icon.ico"
!define MUI_UNICON "assets\mbt_icon.ico"
!define MUI_WELCOMEFINISHPAGE_BITMAP_NOSTRETCH

!define MUI_HEADERIMAGE
!define MUI_HEADERIMAGE_BITMAP_NOSTRETCH

; Do not launch from setup. Silent updates are restarted by the till launcher
; after the installer exits, on the cashier desktop.
!define MUI_FINISHPAGE_LINK "Download Center - portal.mugobyte.com"
!define MUI_FINISHPAGE_LINK_LOCATION "https://portal.mugobyte.com/downloads"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "LICENSE.txt"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Function ResolveShopProfile
    StrCpy $ShopLocalAppData "$LOCALAPPDATA"
    StrCpy $ShopProfile "$PROFILE"
    StrCpy $ShopAppData "$APPDATA"
    InitPluginsDir
    File "/oname=$PLUGINSDIR\resolve_shop_profile.ps1" "deploy\resolve_shop_profile.ps1"
    nsExec::ExecToStack 'powershell -NoProfile -ExecutionPolicy Bypass -File "$PLUGINSDIR\resolve_shop_profile.ps1"'
    Pop $0
    Pop $1
    ${If} $0 == "0"
        ${Do}
            StrCpy $2 $1 18
            ${If} $2 == "SHOP_LOCALAPPDATA="
                StrCpy $ShopLocalAppData $1 "" 18
            ${EndIf}
            StrCpy $2 $1 13
            ${If} $2 == "SHOP_PROFILE="
                StrCpy $ShopProfile $1 "" 13
            ${EndIf}
            StrCpy $2 $1 12
            ${If} $2 == "SHOP_APPDATA="
                StrCpy $ShopAppData $1 "" 12
            ${EndIf}
            ; The stack returns the whole stdout blob once. Parse line by line.
            ${ExitDo}
        ${Loop}
        ; Fallback parse: look for the LOCALAPPDATA line inside the blob.
        Push $1
        Push "SHOP_LOCALAPPDATA="
        Call StrStr
        Pop $3
        ${If} $3 != ""
            StrCpy $ShopLocalAppData $3 "" 18
            ; Trim at first CR/LF
            Push $ShopLocalAppData
            Call TrimFirstLine
            Pop $ShopLocalAppData
        ${EndIf}
        Push $1
        Push "SHOP_PROFILE="
        Call StrStr
        Pop $3
        ${If} $3 != ""
            StrCpy $ShopProfile $3 "" 13
            Push $ShopProfile
            Call TrimFirstLine
            Pop $ShopProfile
        ${EndIf}
        Push $1
        Push "SHOP_APPDATA="
        Call StrStr
        Pop $3
        ${If} $3 != ""
            StrCpy $ShopAppData $3 "" 12
            Push $ShopAppData
            Call TrimFirstLine
            Pop $ShopAppData
        ${EndIf}
    ${EndIf}
    ${If} $ShopLocalAppData == ""
        StrCpy $ShopLocalAppData "$LOCALAPPDATA"
    ${EndIf}
FunctionEnd

Function TrimFirstLine
    Exch $R0
    Push $R1
    Push $R2
    StrCpy $R1 0
    loop:
        StrCpy $R2 $R0 1 $R1
        StrCmp $R2 "" done
        StrCmp $R2 "$\r" done
        StrCmp $R2 "$\n" done
        IntOp $R1 $R1 + 1
        Goto loop
    done:
        StrCpy $R0 $R0 $R1
        Pop $R2
        Pop $R1
        Exch $R0
FunctionEnd

Function StrStr
    Exch $R1
    Exch
    Exch $R2
    Push $R3
    Push $R4
    Push $R5
    StrLen $R3 $R1
    StrCpy $R4 0
    loop:
        StrCpy $R5 $R2 $R3 $R4
        StrCmp $R5 $R1 done
        StrCmp $R5 "" notfound
        IntOp $R4 $R4 + 1
        Goto loop
    notfound:
        StrCpy $R1 ""
        Goto finish
    done:
        StrCpy $R1 $R2 "" $R4
    finish:
        Pop $R5
        Pop $R4
        Pop $R3
        Pop $R2
        Exch $R1
FunctionEnd

; Detect new vs upgrade automatically
Function .onInit
    ${If} ${RunningX64}
        SetRegView 64
    ${EndIf}

    StrCpy $IsUpgrade "0"
    StrCpy $InstallMode "new"
    StrCpy $IsElevated "0"
    StrCpy $MachineDir "$PROGRAMFILES64\MugoByte\MBT POS"

    UserInfo::GetAccountType
    Pop $0
    ${If} $0 == "Admin"
        StrCpy $IsElevated "1"
    ${EndIf}

    Call ResolveShopProfile
    StrCpy $INSTDIR "$ShopLocalAppData\Programs\MugoByte\MBT POS"

    ReadRegStr $0 HKCU "Software\MugoByte\MBT POS" "InstallDir"
    ${If} $0 != ""
        ${If} ${FileExists} "$0\MBT_POS.exe"
            StrCpy $INSTDIR $0
            StrCpy $IsUpgrade "1"
            StrCpy $InstallMode "upgrade"
        ${EndIf}
    ${EndIf}

    ${If} $IsUpgrade == "0"
        ${If} ${FileExists} "$INSTDIR\MBT_POS.exe"
            StrCpy $IsUpgrade "1"
            StrCpy $InstallMode "upgrade"
        ${EndIf}
    ${EndIf}

    ${If} $IsUpgrade == "0"
        ReadRegStr $0 HKLM "Software\MugoByte\MBT POS" "InstallDir"
        ${If} $0 != ""
            ${If} ${FileExists} "$0\MBT_POS.exe"
                StrCpy $IsUpgrade "1"
                StrCpy $InstallMode "upgrade"
            ${EndIf}
        ${EndIf}
    ${EndIf}

    ${If} $IsUpgrade == "0"
        ${If} ${FileExists} "$MachineDir\MBT_POS.exe"
            StrCpy $IsUpgrade "1"
            StrCpy $InstallMode "upgrade"
        ${EndIf}
    ${EndIf}

    ExecWait 'taskkill /F /IM MBT_POS.exe' $0
    ExecWait 'taskkill /F /IM cloudflared.exe' $0
    Sleep 2000
FunctionEnd

;=============================================================================
; Version Info
;=============================================================================
VIProductVersion "${APP_VERSION_QUAD}"
VIAddVersionKey "ProductName"     "MBT POS"
VIAddVersionKey "CompanyName"     "MugoByte Technologies"
VIAddVersionKey "LegalCopyright"  "(c) 2026 MugoByte Technologies"
VIAddVersionKey "FileDescription" "MBT POS Installer - auto new/upgrade"
VIAddVersionKey "FileVersion"     "${APP_VERSION}"
VIAddVersionKey "ProductVersion"  "${APP_VERSION}"

;=============================================================================
; Installer Sections
;=============================================================================
Section "MBT POS" SecMain
    SectionIn RO

    ReadEnvStr $LicenseMachineDir "PROGRAMDATA"
    ${If} $LicenseMachineDir == ""
        StrCpy $LicenseMachineDir "$WINDIR\..\ProgramData"
    ${EndIf}
    StrCpy $LicenseMachineDir "$LicenseMachineDir\MugoByte\MBT POS\license"

    DetailPrint "Install mode: $InstallMode"
    DetailPrint "Per-user install dir: $INSTDIR"

    ; UPGRADE: back up the real runtime paths before replacing binaries.
    ${If} $IsUpgrade == "1"
        DetailPrint "Upgrade detected - backing up database..."
        CreateDirectory "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}"
        CreateDirectory "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\config"
        CreateDirectory "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\license"
        nsExec::ExecToLog 'cmd /C if exist "$ShopLocalAppData\MugoByte\MBT POS\data\mbt_pos.db" copy /Y "$ShopLocalAppData\MugoByte\MBT POS\data\mbt_pos.db" "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\mbt_pos.db"'
        nsExec::ExecToLog 'cmd /C if exist "$ShopLocalAppData\MugoByte\MBT POS\data\mbt_pos.db-wal" copy /Y "$ShopLocalAppData\MugoByte\MBT POS\data\mbt_pos.db-wal" "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\mbt_pos.db-wal"'
        nsExec::ExecToLog 'cmd /C if exist "$ShopLocalAppData\MugoByte\MBT POS\data\mbt_pos.db-shm" copy /Y "$ShopLocalAppData\MugoByte\MBT POS\data\mbt_pos.db-shm" "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\mbt_pos.db-shm"'
        nsExec::ExecToLog 'cmd /C if exist "$ShopLocalAppData\MugoByte\MBT POS\config\*" xcopy /E /I /Y "$ShopLocalAppData\MugoByte\MBT POS\config" "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\config"'
        nsExec::ExecToLog 'cmd /C if exist "$LicenseMachineDir\lc.db" copy /Y "$LicenseMachineDir\lc.db" "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\license\lc.db.machine"'
        nsExec::ExecToLog 'cmd /C if exist "$ShopLocalAppData\MugoByte\.mbt_lic\lc.db" copy /Y "$ShopLocalAppData\MugoByte\.mbt_lic\lc.db" "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\license\lc.db"'
        nsExec::ExecToLog 'cmd /C if exist "$ShopAppData\MugoByte\.mbt_lic\lc.db" copy /Y "$ShopAppData\MugoByte\.mbt_lic\lc.db" "$ShopLocalAppData\MugoByte\MBT POS\backups\pre_upgrade\${APP_VERSION}\license\lc.db.roaming"'
        DetailPrint "Database, settings, and encrypted license backup complete."
    ${Else}
        DetailPrint "New installation - Setup Wizard will run on first launch."
    ${EndIf}

    SetOutPath "$INSTDIR"
    SetOverwrite on

    ; Onedir build: MBT_POS.exe + python311.dll + libs
    File /r "dist\MBT_POS\*.*"

    ; License is machine-scoped. Older releases stored it under whichever
    ; Windows profile performed activation, including alternate UAC admins.
    CreateDirectory "$LicenseMachineDir"
    ${If} $IsElevated == "1"
        nsExec::ExecToLog 'icacls "$LicenseMachineDir" /grant *S-1-5-32-545:(OI)(CI)M /T /C /Q'
    ${EndIf}
    DetailPrint "Recovering any existing per-user activation..."
    nsExec::ExecToLog '"$INSTDIR\MBT_POS.exe" --repair-license-store'

    ; Update helper files stay in deploy so a leftover Program Files helper
    ; can still verify a signed release during the one-time migration.
    SetOutPath "$INSTDIR\deploy"
    File "deploy\MBT_UpdateHelper.ps1"
    File "deploy\register_update_helper.ps1"
    File "deploy\resolve_shop_profile.ps1"
    File "deploy\update_pubkey.xml"
    File "deploy\update_pubkey.pem"
    SetOutPath "$INSTDIR"

    ${If} $IsElevated == "1"
        CreateDirectory "$LicenseMachineDir\..\update_jobs"
        nsExec::ExecToLog 'icacls "$LicenseMachineDir\..\update_jobs" /grant *S-1-5-32-545:(OI)(CI)M /C /Q'
        ; Keep the previous Program Files tree bootable so the 3.1.120 launcher
        ; can restart MBT_POS.exe after this helper-run install. The 3.1.121
        ; launcher then hands off to the per-user copy.
        ${If} ${FileExists} "$MachineDir\MBT_POS.exe"
            DetailPrint "Refreshing leftover Program Files install for one-time restart..."
            nsExec::ExecToLog 'cmd /C xcopy /E /I /Y "$INSTDIR\*" "$MachineDir\"'
            WriteRegStr HKLM "Software\MugoByte\MBT POS" "InstallDir" "$MachineDir"
            WriteRegStr HKLM "Software\MugoByte\MBT POS" "Version"    "${APP_VERSION}"
            WriteRegStr HKLM "Software\MugoByte\MBT POS" "InstallMode" "$InstallMode"
            WriteRegStr HKLM "Software\MugoByte\MBT POS" "PerUserDir" "$INSTDIR"
        ${EndIf}
        DetailPrint "Registering silent update helper task..."
        nsExec::ExecToLog 'powershell -NoProfile -ExecutionPolicy Bypass -File "$INSTDIR\deploy\register_update_helper.ps1"'
    ${EndIf}

    ; Record install mode for support / diagnostics
    CreateDirectory "$ShopLocalAppData\MugoByte\MBT POS"
    CreateDirectory "$ShopLocalAppData\MugoByte\MBT POS\updates"
    FileOpen $1 "$ShopLocalAppData\MugoByte\MBT POS\last_install_mode.txt" w
    FileWrite $1 "$InstallMode$\r$\n"
    FileWrite $1 "version=${APP_VERSION}$\r$\n"
    FileWrite $1 "install_dir=$INSTDIR$\r$\n"
    FileWrite $1 "scope=per-user$\r$\n"
    FileClose $1
    FileOpen $1 "$ShopLocalAppData\MugoByte\MBT POS\per_user_install.txt" w
    FileWrite $1 "$INSTDIR$\r$\n"
    FileClose $1

    WriteRegStr HKCU "Software\MugoByte\MBT POS" "InstallDir" "$INSTDIR"
    WriteRegStr HKCU "Software\MugoByte\MBT POS" "Version"    "${APP_VERSION}"
    WriteRegStr HKCU "Software\MugoByte\MBT POS" "InstallMode" "$InstallMode"

    ; Always write shortcuts into the shop profile. SYSTEM and alternate
    ; administrators must not leave shortcuts on their own desktop.
    CreateDirectory "$ShopAppData\Microsoft\Windows\Start Menu\Programs\MugoByte\MBT POS"
    CreateShortcut  "$ShopAppData\Microsoft\Windows\Start Menu\Programs\MugoByte\MBT POS\MBT POS.lnk" \
                    "$INSTDIR\MBT_POS.exe" "" "$INSTDIR\MBT_POS.exe" 0 \
                    SW_SHOWNORMAL "" "MBT POS - Professional Point of Sale System"
    CreateShortcut  "$ShopAppData\Microsoft\Windows\Start Menu\Programs\MugoByte\MBT POS\Uninstall MBT POS.lnk" \
                    "$INSTDIR\Uninstall.exe"
    CreateShortcut  "$ShopAppData\Microsoft\Windows\Start Menu\Programs\MugoByte\MBT POS\MugoByte Workspace.lnk" \
                    "https://portal.mugobyte.com" "" "$INSTDIR\MBT_POS.exe" 0 \
                    SW_SHOWNORMAL "" "MugoByte Workspace - downloads, licenses, devices"

    CreateShortcut "$ShopProfile\Desktop\MBT POS.lnk" \
                   "$INSTDIR\MBT_POS.exe" "" "$INSTDIR\MBT_POS.exe" 0 \
                   SW_SHOWNORMAL "" "MBT POS"

    ; Point leftover all-users shortcuts at the per-user exe when we can.
    ${If} $IsElevated == "1"
        SetShellVarContext all
        ${If} ${FileExists} "$DESKTOP\MBT POS.lnk"
            CreateShortcut "$DESKTOP\MBT POS.lnk" \
                           "$INSTDIR\MBT_POS.exe" "" "$INSTDIR\MBT_POS.exe" 0 \
                           SW_SHOWNORMAL "" "MBT POS"
        ${EndIf}
        ${If} ${FileExists} "$SMPROGRAMS\MugoByte\MBT POS\MBT POS.lnk"
            CreateShortcut  "$SMPROGRAMS\MugoByte\MBT POS\MBT POS.lnk" \
                            "$INSTDIR\MBT_POS.exe" "" "$INSTDIR\MBT_POS.exe" 0 \
                            SW_SHOWNORMAL "" "MBT POS - Professional Point of Sale System"
        ${EndIf}
        SetShellVarContext current
    ${EndIf}

    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "DisplayName"          "MBT POS"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "DisplayVersion"       "${APP_VERSION}"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "Publisher"            "MugoByte Technologies"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "UninstallString"      "$INSTDIR\Uninstall.exe"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "DisplayIcon"          "$INSTDIR\MBT_POS.exe"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "HelpLink"             "https://portal.mugobyte.com/support"
    WriteRegStr HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "URLInfoAbout"         "https://portal.mugobyte.com"
    WriteRegDWORD HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "NoModify" 1
    WriteRegDWORD HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "NoRepair"  1
    WriteRegDWORD HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS" \
        "EstimatedSize" 80000

    WriteUninstaller "$INSTDIR\Uninstall.exe"

SectionEnd

;=============================================================================
; Uninstaller - AppData (sales, license, settings) left intact
;=============================================================================
Section "Uninstall"
    SetShellVarContext current
    ${If} ${RunningX64}
        SetRegView 64
    ${EndIf}
    ExecWait 'taskkill /F /IM MBT_POS.exe' $0
    ExecWait 'taskkill /F /IM cloudflared.exe' $0

    RMDir /r "$INSTDIR"

    Delete "$DESKTOP\MBT POS.lnk"
    Delete "$SMPROGRAMS\MugoByte\MBT POS\MBT POS.lnk"
    Delete "$SMPROGRAMS\MugoByte\MBT POS\Uninstall MBT POS.lnk"
    Delete "$SMPROGRAMS\MugoByte\MBT POS\MugoByte Workspace.lnk"
    RMDir  "$SMPROGRAMS\MugoByte\MBT POS"
    RMDir  "$SMPROGRAMS\MugoByte"

    DeleteRegKey HKCU "Software\MugoByte\MBT POS"
    DeleteRegKey HKCU \
        "Software\Microsoft\Windows\CurrentVersion\Uninstall\MBT POS"
SectionEnd
