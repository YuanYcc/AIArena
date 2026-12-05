Unicode True
!include "MUI2.nsh"
!include "x64.nsh"
!include "WinVer.nsh"

!ifndef OUT_DIR
  !error "Define OUT_DIR containing the Windows launcher and verified runtime"
!endif
!define PRODUCT "AI Arena Desktop"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\AI Arena Desktop"
Name "${PRODUCT}"
OutFile "${OUT_DIR}/AI-Arena-Desktop-Setup-x64.exe"
InstallDir "$LOCALAPPDATA\Programs\AI Arena Desktop"
RequestExecutionLevel user
SetCompressor /FINAL zlib
ShowInstDetails show
VIProductVersion "0.2.2.1"
VIAddVersionKey "ProductName" "${PRODUCT}"
VIAddVersionKey "FileDescription" "AI Arena Desktop installer"
VIAddVersionKey "FileVersion" "0.2.2.1"
VIAddVersionKey "LegalCopyright" "AI Arena contributors"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_LICENSE "../../LICENSE"
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\AI-Arena-Desktop.exe"
!define MUI_FINISHPAGE_RUN_TEXT "Launch AI Arena Desktop"
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
  ${IfNot} ${RunningX64}
    MessageBox MB_ICONSTOP "AI Arena Desktop requires a Windows x64 system."
    Abort
  ${EndIf}
  ${IfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "AI Arena Desktop requires Windows 10 or Windows 11."
    Abort
  ${EndIf}
FunctionEnd

Section "AI Arena Desktop" App
  SectionIn RO
  SetShellVarContext current
  SetRegView 64
  SetOutPath "$INSTDIR"
  File "${OUT_DIR}/AI-Arena-Desktop.exe"
  File "/oname=LICENSE" "../../LICENSE"
  SetOutPath "$INSTDIR\runtime"
  File "${OUT_DIR}/rootfs.tar.gz"
  File "${OUT_DIR}/rootfs.tar.gz.sha256"
  File "${OUT_DIR}/debian-packages.txt"
  SetOutPath "$INSTDIR"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\AI Arena Desktop"
  CreateShortcut "$SMPROGRAMS\AI Arena Desktop\AI Arena Desktop.lnk" "$INSTDIR\AI-Arena-Desktop.exe"
  CreateShortcut "$DESKTOP\AI Arena Desktop.lnk" "$INSTDIR\AI-Arena-Desktop.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${PRODUCT}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "0.2.2.1"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
  IfSilent wsl_finished
  nsExec::ExecToStack '"$WINDIR\Sysnative\wsl.exe" --version'
  Pop $0
  Pop $1
  StrCmp $0 "0" wsl_finished
  MessageBox MB_YESNO|MB_ICONQUESTION "Install Microsoft's WSL 2 runtime now? Windows may request administrator approval and a restart." IDNO wsl_finished
  ${DisableX64FSRedirection}
  ExecShell "runas" "$WINDIR\System32\wsl.exe" "--install --no-distribution --web-download"
  ${EnableX64FSRedirection}
wsl_finished:
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  SetRegView 64
  Delete "$DESKTOP\AI Arena Desktop.lnk"
  Delete "$SMPROGRAMS\AI Arena Desktop\AI Arena Desktop.lnk"
  RMDir "$SMPROGRAMS\AI Arena Desktop"
  Delete "$INSTDIR\AI-Arena-Desktop.exe"
  Delete "$INSTDIR\LICENSE"
  Delete "$INSTDIR\runtime\rootfs.tar.gz"
  Delete "$INSTDIR\runtime\rootfs.tar.gz.sha256"
  Delete "$INSTDIR\runtime\debian-packages.txt"
  RMDir "$INSTDIR\runtime"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
SectionEnd
