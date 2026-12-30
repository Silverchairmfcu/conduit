; Conduit Desktop for Windows (x64), built with NSIS — the same install the
; Inno Setup script (conduit.iss) makes, for machines that have makensis
; (it also runs on macOS: `brew install makensis`):
;
;   makensis -DAPPVERSION=1.2.0 -DSTAGE=<staged folder> -DOUTPUTDIR=<out> conduit.nsi
;
; Per user, no administrator: %LOCALAPPDATA%\Programs\Conduit. The stage
; folder is what packaging/windows/build.ps1 stages (conduit-desktop.exe,
; conduitd\, harness\harness-shim.exe, conduit.ico, WinSparkle.dll,
; THIRD_PARTY_NOTICES.md). NSIS only packs that folder; the Windows
; binaries must have been built for Windows beforehand (CI or a Windows
; machine; the harness shim included — build.ps1 does that with PyInstaller).
;
; Registrations match conduit.iss: conduit:// links, Conduit.File (document
; types "Open With", never the default), conduit-desktop.exe as an
; application with SupportedTypes. Uninstalling removes the app's folder,
; shortcuts and registrations; the user's data (%LOCALAPPDATA%\Conduit\User
; Data, its logs, the key in Credential Manager, HKCU\Software\Conduit\
; Updates) stays. A running Conduit, its conduitd and the harness shim are
; ended by image name (taskkill) before files are replaced — conduit.iss
; uses Restart Manager instead.
;
; The WinSparkle feed passes Inno's arguments (INSTALLER_ARGUMENTS in
; packaging/winlinux_feed.py: /SILENT /SP- /SUPPRESSMSGBOXES /NORESTART
; /RELAUNCH=1); this script accepts them (and /S).

Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "LogicLib.nsh"

!ifndef APPVERSION
  !error "Pass -DAPPVERSION=X.Y.Z"
!endif
!ifndef STAGE
  !error "Pass -DSTAGE=<the staged install folder>"
!endif
!ifndef OUTPUTDIR
  !define OUTPUTDIR "."
!endif
!ifndef FILEVERSION
  !define FILEVERSION "${APPVERSION}.0"
!endif

!define APPNAME "Conduit"
!define APPEXE "conduit-desktop.exe"
!define UNINST_REG "Software\Microsoft\Windows\CurrentVersion\Uninstall\Conduit"
!define APP_REG "Software\Conduit\Installer"

Name "${APPNAME} ${APPVERSION}"
OutFile "${OUTPUTDIR}\Conduit-${APPVERSION}-windows-x64-setup.exe"
InstallDir "$LOCALAPPDATA\Programs\Conduit"
InstallDirRegKey HKCU "${APP_REG}" "InstallDir"
RequestExecutionLevel user
Icon "conduit.ico"
UninstallIcon "conduit.ico"
VIProductVersion "${FILEVERSION}"
VIAddVersionKey "ProductName" "${APPNAME}"
VIAddVersionKey "FileDescription" "Conduit Desktop Setup"
VIAddVersionKey "FileVersion" "${FILEVERSION}"
VIAddVersionKey "ProductVersion" "${APPVERSION}"
VIAddVersionKey "LegalCopyright" "GPL-3.0"

!define MUI_ICON "conduit.ico"
!define MUI_UNICON "conduit.ico"
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APPEXE}"
!define MUI_FINISHPAGE_RUN_TEXT "Launch Conduit"
!define MUI_WELCOMEPAGE_TITLE "${APPNAME} ${APPVERSION}"
!define MUI_WELCOMEPAGE_TEXT "This installs Conduit for your user account only, into your local Programs folder. Your chats and settings stay where they are."

Var Relaunch

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "Conduit" SecMain
  SectionIn RO
  ; The feed's silent update runs over a running app: end its processes
  ; before their files are replaced.
  Call CloseRunning

  SetOutPath "$INSTDIR"
  File /r "${STAGE}\*.*"

  CreateDirectory "$SMPROGRAMS\Conduit"
  CreateShortCut "$SMPROGRAMS\Conduit\Conduit.lnk" "$INSTDIR\${APPEXE}" "" "$INSTDIR\conduit.ico" 0

  ; conduit:// links.
  WriteRegStr HKCU "Software\Classes\conduit" "" "URL:Conduit"
  WriteRegStr HKCU "Software\Classes\conduit" "URL Protocol" ""
  WriteRegStr HKCU "Software\Classes\conduit\DefaultIcon" "" "$INSTDIR\conduit.ico"
  WriteRegStr HKCU "Software\Classes\conduit\shell\open\command" "" '"$INSTDIR\${APPEXE}" "%1"'
  ; Open With for the Mac's document types (winlinux.py checks the lists
  ; match), never as the default app for any of them.
  WriteRegStr HKCU "Software\Classes\Conduit.File" "" "Conduit"
  WriteRegStr HKCU "Software\Classes\Conduit.File\DefaultIcon" "" "$INSTDIR\conduit.ico"
  WriteRegStr HKCU "Software\Classes\Conduit.File\shell\open\command" "" '"$INSTDIR\${APPEXE}" "%1"'
  WriteRegStr HKCU "Software\Classes\Applications\conduit-desktop.exe" "FriendlyAppName" "Conduit"
  WriteRegStr HKCU "Software\Classes\Applications\conduit-desktop.exe\DefaultIcon" "" "$INSTDIR\conduit.ico"
  WriteRegStr HKCU "Software\Classes\Applications\conduit-desktop.exe\shell\open\command" "" '"$INSTDIR\${APPEXE}" "%1"'
  !macro RegExt EXT
    WriteRegStr HKCU "Software\Classes\${EXT}\OpenWithProgids" "Conduit.File" ""
    WriteRegStr HKCU "Software\Classes\Applications\conduit-desktop.exe\SupportedTypes" "${EXT}" ""
  !macroend
  !insertmacro RegExt ".pdf"
  !insertmacro RegExt ".txt"
  !insertmacro RegExt ".md"
  !insertmacro RegExt ".markdown"
  !insertmacro RegExt ".csv"
  !insertmacro RegExt ".json"
  !insertmacro RegExt ".docx"
  !insertmacro RegExt ".xlsx"
  !insertmacro RegExt ".pptx"
  !insertmacro RegExt ".png"
  !insertmacro RegExt ".jpg"
  !insertmacro RegExt ".jpeg"
  !insertmacro RegExt ".gif"
  !insertmacro RegExt ".webp"

  WriteUninstaller "$INSTDIR\uninstall.exe"
  WriteRegStr HKCU "${APP_REG}" "InstallDir" "$INSTDIR"

  WriteRegStr HKCU "${UNINST_REG}" "DisplayName" "${APPNAME}"
  WriteRegStr HKCU "${UNINST_REG}" "DisplayVersion" "${APPVERSION}"
  WriteRegStr HKCU "${UNINST_REG}" "Publisher" "Conduit"
  WriteRegStr HKCU "${UNINST_REG}" "DisplayIcon" "$INSTDIR\conduit.ico"
  WriteRegStr HKCU "${UNINST_REG}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_REG}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "${UNINST_REG}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_REG}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_REG}" "NoRepair" 1
SectionEnd

Section /o "Desktop shortcut" SecDesktop
  CreateShortCut "$DESKTOP\Conduit.lnk" "$INSTDIR\${APPEXE}" "" "$INSTDIR\conduit.ico" 0
SectionEnd

; Ends a running Conduit, its conduitd and the harness shim (by image name).
Function CloseRunning
  nsExec::ExecToLog 'cmd /c taskkill /IM ${APPEXE} /F >nul 2>&1'
  Pop $0
  nsExec::ExecToLog 'cmd /c taskkill /IM conduitd.exe /F >nul 2>&1'
  Pop $0
  nsExec::ExecToLog 'cmd /c taskkill /IM harness-shim.exe /F >nul 2>&1'
  Pop $0
  Sleep 500
FunctionEnd

Function .onInit
  ${GetOptions} $CMDLINE "/SILENT" $0
  ${If} $0 != ""
    SetSilent silent
  ${EndIf}
  ${GetOptions} $CMDLINE "/RELAUNCH=" $Relaunch
FunctionEnd

; The feed's /RELAUNCH=1: start the app again once the update is in.
Function .onInstSuccess
  ${If} $Relaunch == "1"
    Exec '"$INSTDIR\${APPEXE}"'
  ${EndIf}
FunctionEnd

Function un.onInit
  ${GetOptions} $CMDLINE "/SILENT" $0
  ${If} $0 != ""
    SetSilent silent
  ${EndIf}
FunctionEnd

Section "Uninstall"
  Call un.CloseRunning
  Delete "$SMPROGRAMS\Conduit\Conduit.lnk"
  RMDir "$SMPROGRAMS\Conduit"
  Delete "$DESKTOP\Conduit.lnk"
  DeleteRegKey HKCU "Software\Classes\conduit"
  DeleteRegKey HKCU "Software\Classes\Conduit.File"
  DeleteRegKey HKCU "Software\Classes\Applications\conduit-desktop.exe"
  !macro UnregExt EXT
    DeleteRegValue HKCU "Software\Classes\${EXT}\OpenWithProgids" "Conduit.File"
  !macroend
  !insertmacro UnregExt ".pdf"
  !insertmacro UnregExt ".txt"
  !insertmacro UnregExt ".md"
  !insertmacro UnregExt ".markdown"
  !insertmacro UnregExt ".csv"
  !insertmacro UnregExt ".json"
  !insertmacro UnregExt ".docx"
  !insertmacro UnregExt ".xlsx"
  !insertmacro UnregExt ".pptx"
  !insertmacro UnregExt ".png"
  !insertmacro UnregExt ".jpg"
  !insertmacro UnregExt ".jpeg"
  !insertmacro UnregExt ".gif"
  !insertmacro UnregExt ".webp"
  DeleteRegKey HKCU "${UNINST_REG}"
  DeleteRegKey HKCU "${APP_REG}"
  RMDir /r "$INSTDIR"
SectionEnd

Function un.CloseRunning
  nsExec::ExecToLog 'cmd /c taskkill /IM ${APPEXE} /F >nul 2>&1'
  Pop $0
  nsExec::ExecToLog 'cmd /c taskkill /IM conduitd.exe /F >nul 2>&1'
  Pop $0
  nsExec::ExecToLog 'cmd /c taskkill /IM harness-shim.exe /F >nul 2>&1'
  Pop $0
  Sleep 500
FunctionEnd
