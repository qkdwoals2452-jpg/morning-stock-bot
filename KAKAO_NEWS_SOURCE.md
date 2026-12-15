# Kakao research intake

`kakao_news_source.py` reads an explicitly supplied export of `[정보방] 미국 주식 뉴스 공장`. It preserves multiline text, links and KST posting timestamps, checks the exact room, and assigns stable message IDs across cumulative exports. `select_new_posts` excludes media placeholders, old/future posts and known messages. Checkpoint IDs only after the caller has durably accepted the posts.

These records are research leads (`publication_verified=False`), not eligible news articles or stock recommendations. A future bot adapter must fetch and verify original news/public disclosures before feeding them to event and company validation. Posting time does not establish article publication time. This module does not fetch links, send messages, or change existing news selection.

The connected ChatGPT Drive reader is authenticated separately from GitHub Actions. No runtime credential, public sharing link, or live bot adapter is configured by this change. A separate hourly ChatGPT task reads the private Drive folder for new information; it does not connect the Telegram bot. The Windows exporter remains a separate 5-minute process.

Validation: `python -m unittest test_kakao_news_source -v`. Tests cover Korean encodings, multiline messages, exact room checks, timestamps, media and system entries, and repeated export deduplication. A local read-only run against the user's private export parsed 2,399 messages and returned zero new messages on repeat intake. Private export content is not committed.
## Drive 내보내기 크기 상한 (2026-12-15)

누적 내보내기 본문은 매일 커진다. 2026-12-14 이후 파일이 10MB를 넘으면서 `kakao_drive_bridge.MAX_BYTES`(10MB)에 걸려 `invalid_drive_export`로 매 스캔이 실패했고, `알림 상태`의 마지막 정상 스캔이 2026-12-14 01:25Z에 멈췄다. 오늘 파일은 10,627,954바이트다. 상한을 30MB로 올렸고 본문은 계속 스트리밍으로 읽으며 누적 30MB를 넘으면 `export_too_large`로 거부한다. 10.4MB·36,763건 내보내기 파싱은 로컬에서 0.36초였고, 실패 시 로그에 사유(예외 종류)만 덧붙여 원인을 바로 볼 수 있게 했다(대화 본문·토큰·비공개 URL은 기록하지 않는다).
