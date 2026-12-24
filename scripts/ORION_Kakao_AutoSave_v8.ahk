#Requires AutoHotkey v2.0
#SingleInstance Force
Persistent

; Version 8.1 (2026-12-24):
; - FindOrOpenRoom() never sends Ctrl+A to the KakaoTalk main window.
;   (On Windows KakaoTalk, Ctrl+A is the "친구 추가" shortcut. In v8, if the search box had not
;    received focus within 300ms, Ctrl+A opened the friend-add popup and the room name was typed into it.)
; - After Ctrl+F, polls up to 2 seconds until ControlGetFocus() is really an Edit/RichEdit control.
;   Only then clears the search box with ControlSetText (no Ctrl+A) and types the room name.
;   If the Edit never receives focus, nothing is typed and the cycle aborts with a clear error.
; - A leftover "대화 내보내기 ... 완료" dialog covering the room window is closed only after
;   checking its title, completion text, and 확인 button (no blind Enter/Esc).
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
A_IconTip := "ORION 미국뉴스 v8.1 | Ctrl+Alt+O 저장 / Ctrl+Alt+P 일시정지"
if !AutoEnabled
    MsgBox("Ctrl+Alt+O를 눌러 첫 저장을 확인하세요.`n(방 창이 닫혀 있어도 자동으로 열었다가 저장 후 닫습니다.)`n`n저장 폴더: " OutputDir, "ORION v8.1 첫 저장 확인")

^!o::ExportChat(true)
^!p::ToggleAuto()

ToggleAuto() {
    global AutoEnabled, Settings, LastAttempt
    if IniRead(Settings, "Export", "Validated", "0") != "1" {
        MsgBox("먼저 Ctrl+Alt+O로 첫 저장을 확인해주세요.", "ORION v8.1")
        return
    }
    AutoEnabled := !AutoEnabled
    LastAttempt := A_TickCount
    TrayTip(AutoEnabled ? "5분 간격 자동 저장 시작" : "자동 저장 일시정지", "ORION v8.1")
}

CheckExport() {
    global AutoEnabled, Busy, LastAttempt, IntervalMs
    if AutoEnabled && !Busy && A_TickCount - LastAttempt >= IntervalMs
        ExportChat(false)
}

IsWindowVisible(hwnd) {
    return DllCall("IsWindowVisible", "Int", "Ptr", hwnd) ? true : false
}

GetWindowTitle(hwnd) {
    title := ""
    try title := WinGetTitle("ahk_id " hwnd)
    return title
}

GetWindowDesc(hwnd) {
    if !hwnd
        return "(없음)"
    title := ""
    cls := ""
    try title := WinGetTitle("ahk_id " hwnd)
    try cls := WinGetClass("ahk_id " hwnd)
    return "[" title "] class=" cls " (hwnd=" hwnd ")"
}

; 대상 방과 메인 창을 제외한, 화면에 보이는 카카오톡 팝업(친구 추가·대화 내보내기·다른 이름으로 저장·#32770)을 찾는다.
; 다른 사람과 나눈 일반 채팅 창은 제목이 방 이름이라 걸러지지 않는다.
FindKakaoPopupWindow(mainHwnd := 0) {
    global RoomTitle
    if !mainHwnd
        mainHwnd := FindMainKakao()
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        if hwnd = mainHwnd || !IsWindowVisible(hwnd)
            continue
        title := GetWindowTitle(hwnd)
        if title = "" || title = RoomTitle
            continue
        cls := ""
        try cls := WinGetClass("ahk_id " hwnd)
        if cls = "#32770"
            return hwnd
        if InStr(title, "친구 추가", true) || InStr(title, "대화 내보내기", true) || InStr(title, "다른 이름으로 저장", true) || InStr(title, "Add Friend", true)
            return hwnd
    }
    return 0
}

DescribeKakaoPopups(excludeHwnd := 0) {
    global RoomTitle
    desc := ""
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        if hwnd = excludeHwnd || !IsWindowVisible(hwnd)
            continue
        title := GetWindowTitle(hwnd)
        if title = "" || title = "카카오톡" || title = "KakaoTalk" || title = RoomTitle
            continue
        desc .= (desc = "" ? "" : ", ") "[" title "]"
    }
    return desc = "" ? "(없음)" : desc
}

FindMainKakao() {
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        title := GetWindowTitle(hwnd)
        if title = "카카오톡" || title = "KakaoTalk"
            return hwnd
    }
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        if GetWindowTitle(hwnd) != ""
            return hwnd
    }
    return 0
}

IsEditControlClass(cls) {
    ; 표준 Edit(예: "Edit")와 RichEdit 계열(예: "RichEdit20W", "RICHEDIT50W")만 허용한다.
    return cls != "" && RegExMatch(cls, "i)edit") > 0
}

; ControlGetFocus는 AHK v2에서 포커스된 컨트롤의 HWND(정수)를 돌려준다. 실패 시 0.
GetFocusedControlHwnd(winTitle) {
    focusHwnd := 0
    try focusHwnd := ControlGetFocus(winTitle)
    return focusHwnd
}

; Ctrl+F 이후 최대 timeoutMs 동안 카카오톡 메인 창의 포커스가 Edit 컨트롤로 잡히는지 폴링한다.
; 2초 안에 잡히지 않으면 절대 타이핑하지 않고 에러를 던진다('친구 추가' 팝업 사고 방지).
WaitForSearchEdit(mainHwnd, timeoutMs := 2000) {
    deadline := A_TickCount + timeoutMs
    lastClass := ""
    Loop {
        if !WinActive("ahk_id " mainHwnd)
            throw Error("카카오톡 메인 창이 활성 상태가 아니어서 방 검색을 중단했습니다.")
        focusHwnd := GetFocusedControlHwnd("ahk_id " mainHwnd)
        if focusHwnd {
            focusClass := ""
            try focusClass := WinGetClass("ahk_id " focusHwnd)
            if IsEditControlClass(focusClass) {
                classNN := ""
                try classNN := ControlGetClassNN(focusHwnd)
                return {hwnd: focusHwnd, cls: focusClass, classNN: classNN}
            }
            lastClass := focusClass
        }
        if A_TickCount >= deadline
            break
        Sleep(100)
    }
    throw Error("카카오톡 검색 입력칸(Edit)에 포커스가 잡히지 않아 방 이름을 입력하지 않았습니다(친구 추가 팝업 방지). 마지막 포커스 클래스: " (lastClass = "" ? "없음" : lastClass))
}

FindOrOpenRoom() {
    global RoomTitle
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        if GetWindowTitle(hwnd) = RoomTitle
            return {hwnd: hwnd, openedByScript: false}
    }

    mainHwnd := FindMainKakao()
    if !mainHwnd
        throw Error("카카오톡이 실행되어 있지 않습니다.")

    ; 메인 창을 건드리기 전에 '친구 추가' 같은 다른 카톡 창이 떠 있는지 확인한다.
    popup := FindKakaoPopupWindow(mainHwnd)
    if popup
        throw Error("카카오톡에 다른 창이 열려 있어 방을 자동으로 열지 않았습니다: " GetWindowDesc(popup))

    WinActivate("ahk_id " mainHwnd)
    if !WinWaitActive("ahk_id " mainHwnd,, 5)
        throw Error("카카오톡 메인 창을 활성화하지 못했습니다.")
    Sleep(500)
    Send("^2")          ; 채팅 탭으로 이동
    Sleep(500)
    if !WinActive("ahk_id " mainHwnd)
        throw Error("카카오톡 메인 창이 활성 상태가 아니어서 방 검색을 중단했습니다.")

    ; Ctrl+F로 검색창에 포커스를 보낸다. Ctrl+A는 절대 보내지 않는다(윈도우 카톡에서 '친구 추가' 단축키).
    Send("^f")
    search := WaitForSearchEdit(mainHwnd, 2000)
    WriteLog("SEARCH_FOCUS v8.1 | class=" search.cls " classNN=" search.classNN)

    ; 검색창 비우기: 포커스가 확인된 Edit 컨트롤에 ControlSetText(WM_SETTEXT)로 빈 문자열을 직접 넣는다.
    ; Ctrl+A 대신 이 방식을 쓰는 이유: Ctrl+A는 포커스가 검색창을 벗어나는 순간 '친구 추가' 팝업을 연다.
    ControlSetText("", search.hwnd)
    Sleep(100)
    residual := ""
    try residual := ControlGetText(search.hwnd)
    if residual != "" {
        ; WM_SETTEXT가 먹지 않는 컨트롤이면, 활성 창과 포커스를 다시 확인한 뒤에만 Backspace로 지운다.
        if !WinActive("ahk_id " mainHwnd) || GetFocusedControlHwnd("ahk_id " mainHwnd) != search.hwnd
            throw Error("검색 입력칸 포커스가 바뀌어 방 이름을 입력하지 않았습니다.")
        Send("{End}")
        Send("{Backspace " (StrLen(residual) + 5) "}")
        Sleep(100)
        try residual := ControlGetText(search.hwnd)
        if residual != ""
            throw Error("검색 입력칸을 비우지 못해 방 이름을 입력하지 않았습니다.")
    }

    ; 방 이름을 치기 직전에 메인 창 활성 + 같은 Edit 컨트롤에 포커스가 남아 있는지 다시 확인한다.
    if !WinActive("ahk_id " mainHwnd) || GetFocusedControlHwnd("ahk_id " mainHwnd) != search.hwnd
        throw Error("검색 입력칸 포커스가 바뀌어 방 이름을 입력하지 않았습니다.")
    SendText(RoomTitle)
    Sleep(700)

    ; Enter로 연다. 이 시점에 메인 창이 비활성이면(다른 창이 떴으면) Enter를 보내지 않는다.
    if !WinActive("ahk_id " mainHwnd)
        throw Error("카카오톡 메인 창이 활성 상태가 아니어서 방 열기를 중단했습니다. 현재 활성 창: " GetWindowDesc(WinExist("A")))
    Send("{Enter}")

    Loop 24 {
        Sleep(250)
        for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
            if GetWindowTitle(hwnd) = RoomTitle
                return {hwnd: hwnd, openedByScript: true}
        }
    }
    throw Error("대상 방 창을 자동으로 열지 못했습니다: " RoomTitle " / 열린 카톡 창: " DescribeKakaoPopups())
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

FindExportDoneDialog() {
    for hwnd in WinGetList("ahk_exe KakaoTalk.exe") {
        if !IsWindowVisible(hwnd)
            continue
        title := GetWindowTitle(hwnd)
        if InStr(title, "대화 내보내기", true) || InStr(title, "내보내기", true)
            return hwnd
    }
    return 0
}

GetDialogInfo(hwnd) {
    info := {text: "", okHwnd: 0}
    for ctrlHwnd in WinGetControlsHwnd("ahk_id " hwnd) {
        cls := ""
        try cls := WinGetClass("ahk_id " ctrlHwnd)
        txt := ""
        try txt := ControlGetText(ctrlHwnd)
        if txt != ""
            info.text .= (info.text = "" ? "" : " | ") txt
        if cls = "Button" && info.okHwnd = 0 {
            norm := RegExReplace(StrReplace(txt, "&", ""), "\s", "")
            if InStr(norm, "확인") || norm = "OK"
                info.okHwnd := ctrlHwnd
        }
    }
    return info
}

; '대화 내보내기' 팝업이 방 창을 가리고 있을 때만 안전하게 닫는다.
; - 제목에 '대화 내보내기'(또는 '내보내기')가 있고,
; - 본문에 '완료' 또는 '100%'가 확인되며(본문을 읽을 수 없으면 통과),
; - '확인' 버튼이 실제로 있을 때만 그 버튼을 ControlClick한다.
; - 진행 중(완료 문구 없음)·버튼 없음·닫히지 않음은 건드리지 않고 상태 문자열로 돌려준다.
; 반환값: "none" | "closed" | "running" | "no_button" | "stuck"
DismissExportDoneDialog(timeoutMs := 0) {
    deadline := A_TickCount + timeoutMs
    Loop {
        hwnd := FindExportDoneDialog()
        if hwnd {
            info := {text: "", okHwnd: 0}
            try info := GetDialogInfo(hwnd)
            looksDone := InStr(info.text, "완료") || InStr(info.text, "100%")
            if !looksDone && info.text != ""
                return "running"
            if info.okHwnd = 0
                return "no_button"
            WriteLog("DISMISS_DONE_DIALOG v8.1 | title=[" GetWindowTitle(hwnd) "] text=[" SubStr(info.text, 1, 160) "]")
            try ControlClick(info.okHwnd)
            untilTick := A_TickCount + 2000
            while WinExist("ahk_id " hwnd) && A_TickCount < untilTick
                Sleep(100)
            if WinExist("ahk_id " hwnd) {
                WriteLog("DISMISS_DONE_DIALOG_FAILED v8.1 | still open")
                return "stuck"
            }
            return "closed"
        }
        if A_TickCount >= deadline
            return "none"
        Sleep(150)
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
        ; 직전 내보내기 완료 팝업이 남아 방 창을 가리는 경우: 제목·완료 문구·확인 버튼을 확인한 뒤에만 닫는다.
        doneStatus := DismissExportDoneDialog(0)
        if doneStatus != "none" && doneStatus != "closed" {
            if doneStatus = "running"
                throw Error("카카오톡 '대화 내보내기'가 아직 진행 중이라 이번 주기는 건너뜁니다.")
            throw Error("카카오톡 '대화 내보내기' 창을 안전하게 닫지 못했습니다(" doneStatus "). 확인 버튼을 직접 한 번 눌러 주세요.")
        }
        if WinExist("ahk_class #32770 ahk_exe KakaoTalk.exe")
            throw Error("카카오톡에 열린 대화상자가 있어 이번 주기는 건너뜁니다: " DescribeKakaoPopups())
        popup := FindKakaoPopupWindow()
        if popup
            throw Error("카카오톡에 '" WinGetTitle("ahk_id " popup) "' 창이 열려 있어 이번 주기는 건너뜁니다. 창을 닫아 주세요.")

        room := FindOrOpenRoom()
        roomHwnd := room.hwnd
        openedByScript := room.openedByScript

        WinActivate("ahk_id " roomHwnd)
        if !WinWaitActive("ahk_id " roomHwnd,, 5) {
            ; 방 창이 완료 팝업에 가려져 활성화되지 못한 경우: 안전하게 확인 후 팝업을 닫고 한 번 더 시도한다.
            if DismissExportDoneDialog(0) = "closed" {
                WinActivate("ahk_id " roomHwnd)
                WinWaitActive("ahk_id " roomHwnd,, 3)
            }
            if !WinActive("ahk_id " roomHwnd)
                throw Error("미국뉴스 방을 활성화하지 못했습니다. 현재 활성 창: " GetWindowDesc(WinExist("A")) " / 카톡 창: " DescribeKakaoPopups(roomHwnd))
        }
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
        WriteLog("SAVE_REQUEST v8.1 | " path)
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
        ; 완료 팝업은 약간 늦게 뜰 수 있어 최대 4초 기다리며 제목·완료 문구·확인 버튼을 확인한 뒤 닫는다.
        doneStatus := DismissExportDoneDialog(4000)
        WriteLog("EXPORT_DONE_POPUP v8.1 | " doneStatus)
        IniWrite("1", Settings, "Export", "Validated")
        AutoEnabled := true
        WriteLog("SAVED v8.1 | " path)
        CleanupOldExports(5)
        if manual
            MsgBox("v8.1: 대상 방 이름과 TXT 저장을 확인했습니다.`n`n" path "`n`n5분 간격 자동 저장을 시작합니다.`n방 창을 닫아 두셔도 자동으로 열었다가 저장 후 닫습니다.`nCtrl+Alt+P: 일시정지/재개", "ORION v8.1 저장 확인")
    } catch as err {
        WriteLog("FAILED v8.1 | " err.Message)
        if fatalHeaderMismatch || (manual && IniRead(Settings, "Export", "Validated", "0") != "1") {
            AutoEnabled := false
            IniWrite("0", Settings, "Export", "Validated")
            if manual
                MsgBox(err.Message "`n`n이 화면을 보내주세요. 자동 저장은 중지했습니다.", "ORION v8.1 저장 확인 필요")
            else
                TrayTip(err.Message " 자동 저장을 중지했습니다.", "ORION v8.1")
        } else {
            ; Transient error: keep AutoEnabled intact and retry in 60 seconds.
            LastAttempt := A_TickCount - IntervalMs + 60000
            if manual
                MsgBox(err.Message "`n`n일시적인 오류라 1분 뒤 다시 시도합니다.", "ORION v8.1 안내")
            else
                TrayTip(err.Message " (1분 뒤 재시도)", "ORION v8.1")
        }
    } finally {
        if openedByScript && roomHwnd && WinExist("ahk_id " roomHwnd) {
            try WinClose("ahk_id " roomHwnd)
            Sleep(200)
            if WinExist("ahk_id " roomHwnd) {
                ; 완료 팝업이 방 창 닫기를 막은 경우에만 안전하게 팝업을 닫고 다시 시도한다.
                closeStatus := ""
                try closeStatus := DismissExportDoneDialog(0)
                if closeStatus = "closed"
                    WinClose("ahk_id " roomHwnd)
            }
        }
        Busy := false
    }
}
