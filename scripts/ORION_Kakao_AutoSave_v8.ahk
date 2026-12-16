#Requires AutoHotkey v2.0
#SingleInstance Force
Persistent

; Version 8:
; - Transient errors no longer permanently disable auto-save (retries in 60s).
; - If the target room window is closed, opens it from KakaoTalk main window, exports, and closes it again.
global RoomTitle := "[정보방] 미국 주식 뉴스 공장"
global Settings := A_ScriptDir "\ORION_Kakao_Settings.ini"
global LogPath := A_ScriptDir "\ORION_Kakao_Export.log"
global OutputDir := IniRead(Settings, "Export", "Folder", "")
global AutoEnabled := false
global Busy := false
global LastAttempt := A_TickCount
global IntervalMs := 300000

if OutputDir = "" || !DirExist(OutputDir) {
    base := DirSelect(, 3, "Google Drive의 내 드라이브 폴더를 선택하세요. 그 안에 ORION_US_News 폴더를 만듭니다.")
    if base = ""
        ExitApp()
    OutputDir := RTrim(base, "\") "\ORION_US_News"
    DirCreate(OutputDir)
    IniWrite(OutputDir, Settings, "Export", "Folder")
    IniWrite("0", Settings, "Export", "Validated")
}
AutoEnabled := IniRead(Settings, "Export", "Validated", "0") = "1"
SetTimer(CheckExport, 10000)
A_IconTip := "ORION 미국뉴스 v8 | Ctrl+Alt+O 저장 / Ctrl+Alt+P 일시정지"
if !AutoEnabled
    MsgBox("Ctrl+Alt+O를 눌러 첫 저장을 확인하세요.`n(방 창이 닫혀 있어도 자동으로 열었다가 저장 후 닫습니다.)`n`n저장 폴더: " OutputDir, "ORION v8 첫 저장 확인")

^!o::ExportChat(true)
^!p::ToggleAuto()

ToggleAuto() {
    global AutoEnabled, Settings, LastAttempt
    if IniRead(Settings, "Export", "Validated", "0") != "1" {
        MsgBox("먼저 Ctrl+Alt+O로 첫 저장을 확인해주세요.", "ORION")
        return
    }
    AutoEnabled := !AutoEnabled
    LastAttempt := A_TickCount
    TrayTip(AutoEnabled ? "5분 간격 자동 저장 시작" : "자동 저장 일시정지", "ORION")
}

CheckExport() {
    global AutoEnabled, Busy, LastAttempt, IntervalMs
    if AutoEnabled && !Busy && A_TickCount - LastAttempt >= IntervalMs
        ExportChat(false)
}

FindMainKakao() {
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        title := WinGetTitle("ahk_id " hwnd)
        if title = "카카오톡" || title = "KakaoTalk"
            return hwnd
    }
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        if WinGetTitle("ahk_id " hwnd) != ""
            return hwnd
    }
    return 0
}

FindOrOpenRoom() {
    global RoomTitle
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        if WinGetTitle("ahk_id " hwnd) = RoomTitle
            return {hwnd: hwnd, openedByScript: false}
    }

    mainHwnd := FindMainKakao()
    if !mainHwnd
        throw Error("카카오톡이 실행되어 있지 않습니다.")

    WinActivate("ahk_id " mainHwnd)
    if !WinWaitActive("ahk_id " mainHwnd,, 5)
        throw Error("카카오톡 메인 창을 활성화하지 못했습니다.")
    Sleep(300)
    Send("^2")
    Sleep(300)
    Send("^f")
    Sleep(300)
    Send("^a")
    SendText(RoomTitle)
    Sleep(700)
    Send("{Enter}")

    Loop 20 {
        Sleep(250)
        for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
            if WinGetTitle("ahk_id " hwnd) = RoomTitle
                return {hwnd: hwnd, openedByScript: true}
        }
    }
    throw Error("대상 방 창을 자동으로 열지 못했습니다: " RoomTitle)
}

HeaderMatches(path) {
    global RoomTitle
    for encoding in ["UTF-8", "CP949"] {
        header := FileRead(path, "m4096 " encoding)
        firstLine := StrSplit(header, "`n")[1]
        if InStr(firstLine, RoomTitle, true)
            return true
    }
    return false
}

WriteLog(status) {
    global LogPath
    FileAppend(FormatTime(, "yyyy-MM-dd HH:mm:ss") " | " status "`n", LogPath, "UTF-8")
}

CleanupOldExports(keepCount := 5) {
    global OutputDir
    files := []
    Loop Files, OutputDir "\ORION_US_News_*.txt" {
        files.Push({mtime: FileGetTime(A_LoopFileFullPath, "M"), path: A_LoopFileFullPath})
    }
    if files.Length <= keepCount
        return
    ; Sort newest first by modified timestamp
    n := files.Length
    Loop n - 1 {
        i := A_Index
        j := i + 1
        while j <= n {
            if files[j].mtime > files[i].mtime {
                tmp := files[i]
                files[i] := files[j]
                files[j] := tmp
            }
            j++
        }
    }
    deleted := 0
    Loop files.Length - keepCount {
        idx := keepCount + A_Index
        try {
            FileDelete(files[idx].path)
            deleted++
        }
    }
    if deleted > 0
        WriteLog("CLEANUP | deleted=" deleted ", kept=" keepCount)
}

FilenameMatches(actual, expected) {
    return actual = expected || (SubStr(expected, -4) = ".txt" && actual = SubStr(expected, 1, -4))
}

ReadFilename(hwnd, dialog) {
    if !WinActive("ahk_id " dialog)
        throw Error("저장 창 포커스가 바뀌었습니다.")
    savedClipboard := ClipboardAll()
    try {
        ControlFocus(hwnd, "ahk_id " dialog)
        if ControlGetFocus("ahk_id " dialog) != hwnd
            throw Error("파일 이름 입력칸의 포커스를 확인하지 못했습니다.")
        A_Clipboard := ""
        Send("^a")
        Send("^c")
        if !ClipWait(2)
            throw Error("파일 이름을 복사하지 못했습니다. 저장하지 않았습니다.")
        return A_Clipboard
    } finally {
        A_Clipboard := savedClipboard
    }
}

ExportChat(manual := false) {
    global Busy, LastAttempt, IntervalMs, OutputDir, RoomTitle, AutoEnabled, Settings
    if Busy
        return
    Busy := true
    LastAttempt := A_TickCount
    roomHwnd := 0
    openedByScript := false
    fatalHeaderMismatch := false
    try {
        if WinExist("ahk_class #32770 ahk_exe KakaoTalk.exe")
            throw Error("카카오톡에 열린 대화상자가 있어 이번 주기는 건너뜁니다.")
        room := FindOrOpenRoom()
        roomHwnd := room.hwnd
        openedByScript := room.openedByScript

        WinActivate("ahk_id " roomHwnd)
        if !WinWaitActive("ahk_id " roomHwnd,, 5)
            throw Error("미국뉴스 방을 활성화하지 못했습니다.")
        Sleep(500)
        if !WinActive("ahk_id " roomHwnd) || WinGetTitle("ahk_id " roomHwnd) != RoomTitle
            throw Error("창이 바뀌어 저장을 중단했습니다.")
        Send("^s")
        dialog := WinWaitActive("다른 이름으로 저장 ahk_exe KakaoTalk.exe",, 8)
        if !dialog
            throw Error("다른 이름으로 저장 창을 찾지 못했습니다.")
        path := OutputDir "\ORION_US_News_" FormatTime(, "yyyyMMdd_HHmmss") "_" A_TickCount ".txt"
        Send("!n")
        Sleep(300)
        nameControl := ControlGetFocus("ahk_id " dialog)
        nameClass := nameControl ? WinGetClass("ahk_id " nameControl) : ""
        if !RegExMatch(nameClass, "i)^(Edit|RichEdit)[A-Za-z0-9_.]*$")
            throw Error("파일 이름 입력칸을 찾지 못했습니다. 현재 종류: " nameClass " / 식별번호: " nameControl)
        Send("^a")
        SendText(path)
        Sleep(300)
        enteredPath := ReadFilename(nameControl, dialog)
        if !FilenameMatches(enteredPath, path) {
            WriteLog("PATH_MISMATCH | expected=[" path "] | actual=[" enteredPath "]")
            throw Error("파일 이름 확인에 실패했습니다. 저장하지 않았습니다.")
        }
        Send("{Tab}")
        Sleep(300)
        if !FilenameMatches(ReadFilename(nameControl, dialog), path)
            throw Error("저장 경로가 확정되지 않았습니다. 저장하지 않았습니다.")
        if !WinActive("ahk_id " dialog)
            throw Error("저장 창 포커스가 바뀌었습니다.")
        Send("{Tab}")
        Sleep(300)
        WriteLog("SAVE_REQUEST v8 | " path)
        Send("!s")
        previousSize := -1
        stable := 0
        verified := false
        Loop 120 {
            Sleep(500)
            if !FileExist(path)
                continue
            size := FileGetSize(path)
            stable := size > 0 && size = previousSize ? stable + 1 : 0
            previousSize := size
            if stable >= 6 {
                if !HeaderMatches(path) {
                    fatalHeaderMismatch := true
                    throw Error("TXT 첫 줄에서 대상 방 이름을 확인하지 못했습니다. 파일을 확인해주세요.")
                }
                verified := true
                break
            }
        }
        if !verified
            throw Error("지정한 TXT 저장을 확인하지 못했습니다.")
        for done in WinGetList("대화 내보내기 ahk_exe KakaoTalk.exe") {
            for ctrl in WinGetControls("ahk_id " done) {
                if InStr(ctrl, "Button") = 1 && StrReplace(ControlGetText(ctrl, "ahk_id " done), "&") = "확인" {
                    ControlClick(ctrl, "ahk_id " done)
                    break
                }
            }
        }
        IniWrite("1", Settings, "Export", "Validated")
        AutoEnabled := true
        WriteLog("SAVED v8 | " path)
        CleanupOldExports(5)
        if manual
            MsgBox("v8: 대상 방 이름과 TXT 저장을 확인했습니다.`n`n" path "`n`n5분 간격 자동 저장을 시작합니다.`n방 창을 닫아 두셔도 자동으로 열었다가 저장 후 닫습니다.`nCtrl+Alt+P: 일시정지/재개", "ORION v8 저장 확인")
    } catch as err {
        WriteLog("FAILED v8 | " err.Message)
        if fatalHeaderMismatch || (manual && IniRead(Settings, "Export", "Validated", "0") != "1") {
            AutoEnabled := false
            IniWrite("0", Settings, "Export", "Validated")
            if manual
                MsgBox(err.Message "`n`n이 화면을 보내주세요. 자동 저장은 중지했습니다.", "ORION 저장 확인 필요")
            else
                TrayTip(err.Message " 자동 저장을 중지했습니다.", "ORION")
        } else {
            ; Transient error: keep AutoEnabled intact and retry in 60 seconds.
            LastAttempt := A_TickCount - IntervalMs + 60000
            if manual
                MsgBox(err.Message "`n`n일시적인 오류라 1분 뒤 다시 시도합니다.", "ORION 안내")
            else
                TrayTip(err.Message " (1분 뒤 재시도)", "ORION")
        }
    } finally {
        if openedByScript && roomHwnd && WinExist("ahk_id " roomHwnd)
            WinClose("ahk_id " roomHwnd)
        Busy := false
    }
}
