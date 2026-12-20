# 개인정보처리방침 — ORION Drive Bridge

최종 수정일: 2026-12-21

ORION Drive Bridge(이하 "본 앱")는 공개 서비스가 아니라 **저장소 소유자 본인(qkdwoals2452@gmail.com)의 개인 계정 전용 자동화 도구**입니다. 본 앱은 다른 사용자의 가입·이용을 받지 않으며, 타인의 데이터를 수집·저장·이용·판매·제3자 제공하지 않습니다.

## 1. 사용하는 Google 권한

- `https://www.googleapis.com/auth/drive.readonly` (Google Drive 읽기 전용)
- OAuth 권한 자체는 계정 단위 읽기 범위이지만, 구현(`kakao_drive_bridge.py`)은 아래 지정 폴더의 `.txt` 파일만 조회·읽기 하도록 요청을 제한합니다.

## 2. 접근·처리하는 데이터

- **대상**: 본인 Google Drive 내 `ORION_US_News` 폴더(폴더 ID `188Lv-7_iifjiYyiUyiJXNPrHFmSzbpd3`)에 있는 카카오톡 내보내기 TXT 파일(`text/plain`, `.txt`).
- **파일 내용**: 카카오톡 방 `[정보방] 미국 주식 뉴스 공장`의 대화 내보내기로, 메시지 텍스트·링크·게시 시각이 포함됩니다.
- **저장 범위**: 원본 대화 본문과 보낸 사람 이름은 저장소, GitHub Actions 체크포인트, 로그에 저장하지 않습니다. 알림 상태 저장소에는 처리한 메시지 ID와 공개 원문 링크 등 처리 상태만 저장합니다. 비공개 내보내기 원문은 Git 저장소에 커밋하지 않습니다.

## 3. 이용 목적

- 본인이 참여하는 카카오톡 방의 미국 주식 관련 뉴스 후보를 수집하고, 공개 원문 기사 확인을 거쳐 ORION 뉴스 알림·분석 파이프라인에 전달하는 용도로만 사용합니다. 광고·프로파일링·판매에 사용하지 않습니다.

## 4. 인증 정보

- OAuth 클라이언트 ID·시크릿·리프레시 토큰은 GitHub Actions 저장소 시크릿(`ORION_DRIVE_CLIENT_ID`, `ORION_DRIVE_CLIENT_SECRET`, `ORION_DRIVE_REFRESH_TOKEN`) 및 소유자의 비밀 보관 공간에만 보관하며, 소스 코드·로그·공개 저장소에 기록하지 않습니다.

## 5. 권한 철회 및 삭제(이용 중단)

소유자는 언제든 다음 방법으로 본 앱의 접근을 중단할 수 있습니다.

- Google 계정의 [앱 액세스 권한 관리](https://myaccount.google.com/permissions)에서 본 앱의 액세스 권한 철회
- GitHub 저장소 `qkdwoals2452-jpg/morning-stock-bot`의 Actions 시크릿에서 `ORION_DRIVE_*` 삭제 및 관련 워크플로 비활성화
- 지정 폴더의 내보내기 파일 삭제

## 6. 문의

- GitHub 저장소 이슈: https://github.com/qkdwoals2452-jpg/morning-stock-bot/issues
- 소유자 이메일: qkdwoals2452@gmail.com
