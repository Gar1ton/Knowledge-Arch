; Knowledge Arch installer hooks (tauri.conf.json > bundle.windows.nsis.installerHooks).
; Kept ASCII-only: NSIS reads BOM-less includes in the system code page.
;
; Before installing or uninstalling: Tauri only checks the main executable, but processes started
; from the bundled Python can outlive it (PDF extraction workers of a backend that was killed hold
; python\DLLs\*.pyd open, and the copy fails with "cannot write"). So close the running app the way
; Tauri does, give its backend a few seconds to exit by itself, then terminate whatever still runs
; from $INSTDIR\python. Restart Manager finds them by executable path, so other Pythons are safe.
; Tauri's own CheckIfAppIsRunning runs right after these hooks and then finds nothing.

!define KA_RM_PROCESS_INFO_SIZE 668 ; sizeof(RM_PROCESS_INFO); the pid is its first field
!define KA_RM_MAX_PROCESSES 64
!define /math KA_RM_BUFFER_SIZE ${KA_RM_PROCESS_INFO_SIZE} * ${KA_RM_MAX_PROCESSES}
!define KA_BACKEND_EXIT_POLLS 12 ; x 500 ms

!macro KA_STOP_RUNNING_PROCESSES
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  Push $6
  Push $7
  Push $R0
  Push $R1
  Push $R9
  StrCpy $R9 0 ; how many 500 ms polls the backend gets to exit by itself

  ; 1. The app itself (same prompt and Restart Manager shutdown as Tauri's CheckIfAppIsRunning).
  !insertmacro RestartManager_StartSession $R0
  ${If} $R0 != ""
    !insertmacro RestartManager_RegisterFile $R0 "$INSTDIR\${MAINBINARYNAME}.exe"
    ${If} $0 = 0
      System::Call 'RSTRTMGR::RmGetList(i R0, *i .r1, *i .r2, p 0, *i .r3) i .r0'
      ${If} $0 = ${ERROR_MORE_DATA}
        ${IfNot} ${Silent}
        ${AndIf} $PassiveMode <> 1
          nsis_tauri_utils::StrReplace "$(appRunningOkKill)" "{{product_name}}" "${PRODUCTNAME}"
          Pop $R1
          ${If} ${Cmd} `MessageBox MB_OKCANCEL "$R1" IDCANCEL`
            nsis_tauri_utils::StrReplace "$(appRunning)" "{{product_name}}" "${PRODUCTNAME}"
            Pop $R1
            !insertmacro RestartManager_EndSession $R0
            Abort $R1
          ${EndIf}
        ${EndIf}
        System::Call 'RSTRTMGR::RmShutdown(i R0, i ${RmForceShutdown}, p 0) i .r0'
        StrCpy $R9 ${KA_BACKEND_EXIT_POLLS}
      ${EndIf}
    ${EndIf}
    !insertmacro RestartManager_EndSession $R0
  ${EndIf}

  ; 2. Whatever still runs from the bundled Python.
  ${Do}
    !insertmacro RestartManager_StartSession $R0
    ${If} $R0 == ""
      ${ExitDo}
    ${EndIf}
    !insertmacro RestartManager_RegisterFile $R0 "$INSTDIR\python\python.exe"
    ${If} ${FileExists} "$INSTDIR\python\uv.exe"
      !insertmacro RestartManager_RegisterFile $R0 "$INSTDIR\python\uv.exe"
    ${EndIf}
    System::Alloc ${KA_RM_BUFFER_SIZE}
    Pop $4
    System::Call 'RSTRTMGR::RmGetList(i R0, *i .r1, *i ${KA_RM_MAX_PROCESSES} r2, p r4, *i .r3) i .r0'
    ${If} $0 <> 0
    ${OrIf} $2 = 0
      System::Free $4
      !insertmacro RestartManager_EndSession $R0
      ${ExitDo}
    ${EndIf}
    ${If} $R9 > 0
      ; the backend of an app that was just closed is still shutting down: let it finish
      System::Free $4
      !insertmacro RestartManager_EndSession $R0
      IntOp $R9 $R9 - 1
      Sleep 500
      ${Continue}
    ${EndIf}
    StrCpy $5 0
    ${DoWhile} $5 < $2
      IntOp $6 $5 * ${KA_RM_PROCESS_INFO_SIZE}
      IntPtrOp $6 $6 + $4
      System::Call "*$6(i .r7)"
      ; PROCESS_TERMINATE | SYNCHRONIZE
      System::Call 'kernel32::OpenProcess(i 0x00100001, i 0, i r7) p .r6'
      ${If} $6 P<> 0
        System::Call 'kernel32::TerminateProcess(p r6, i 1)'
        System::Call 'kernel32::WaitForSingleObject(p r6, i 5000)'
        System::Call 'kernel32::CloseHandle(p r6)'
      ${EndIf}
      IntOp $5 $5 + 1
    ${Loop}
    System::Free $4
    !insertmacro RestartManager_EndSession $R0
    ${ExitDo}
  ${Loop}

  Pop $R9
  Pop $R1
  Pop $R0
  Pop $7
  Pop $6
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro KA_STOP_RUNNING_PROCESSES
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro KA_STOP_RUNNING_PROCESSES
!macroend

; Tauri's own "Delete the application data" only removes the folders named after the bundle
; identifier (WebView cache); our data lives in "Knowledge Arch" folders. When the box is ticked
; and this is not an update, delete it with the rules of src/wipe.rs:
; - the platform default folders are removed entirely;
; - a custom data folder (written by the shell to %APPDATA%\Knowledge Arch\data-dir.txt, UTF-16LE)
;   is removed entirely only when it holds .knowledge-arch-owned, otherwise only the app's own
;   entries go (same list as KNOWN_ENTRIES in wipe.rs; a wipe.rs test keeps them in sync).
; The keychain master key stays in Credential Manager; it is useless once the data is gone.

!macro KA_REMOVE_ENTRY PATH
  RmDir /r "${PATH}"
  Delete "${PATH}"
!macroend

!macro KA_REMOVE_KNOWN_ENTRIES DIR
  !insertmacro KA_REMOVE_ENTRY "${DIR}\.knowledge-arch-owned"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\.ka_server.lock"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\.legacy_import"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\.r2_restore_rollback"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\.r2_restore_staging"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\agent-connection.json"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\embedding_cache.db"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\embedding_cache.db-journal"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\embedding_cache.db-shm"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\embedding_cache.db-wal"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\extras"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\index_compatibility.json"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\knowledge_repository.db"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\knowledge_repository.db-journal"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\knowledge_repository.db-shm"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\knowledge_repository.db-wal"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\library"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\lightrag_workspaces"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\logs"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\managed_docs"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\secrets"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\settings.json"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\uploads"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\vector_store.db"
  !insertmacro KA_REMOVE_ENTRY "${DIR}\zotero_web_cache"
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $DeleteAppDataCheckboxState = 1
  ${AndIf} $UpdateMode <> 1
    Push $R0
    Push $R1
    Push $R2
    SetShellVarContext current
    StrCpy $R1 ""
    ClearErrors
    FileOpen $R0 "$APPDATA\Knowledge Arch\data-dir.txt" r
    ${IfNot} ${Errors}
      FileReadUTF16LE $R0 $R1
      FileClose $R0
    ${EndIf}
    StrLen $R2 $R1
    ; never touch a drive root (C:\) or the user profile itself
    ${If} $R2 > 3
    ${AndIf} $R1 != $PROFILE
      ${If} ${FileExists} "$R1\.knowledge-arch-owned"
        RmDir /r "$R1"
      ${Else}
        !insertmacro KA_REMOVE_KNOWN_ENTRIES "$R1"
        RmDir "$R1"
      ${EndIf}
    ${EndIf}
    RmDir /r "$LOCALAPPDATA\Knowledge Arch"
    RmDir /r "$APPDATA\Knowledge Arch"
    Pop $R2
    Pop $R1
    Pop $R0
  ${EndIf}
!macroend
