"""ORION 공통 설정.

비밀값(텔레그램 봇 토큰, DART 오픈API 키, OpenAI API 키)은 소스에 두지 않는다.
- GitHub Actions: 저장소 Secrets에 등록한 값이 워크플로 env로 들어온다.
- 로컬 실행: 셸 환경변수 또는 `.streamlit/secrets.toml`(git 제외)로 지정한다.

환경변수 이름은 기존 워크플로 규칙(`ORION_` 접두사)을 따른다.
값이 비어 있으면 실행 중 해당 기능이 "미설정"으로 드러나도록 두고, 조용히 넘어가지 않는다.
"""

import os


def _secret(*names, default=""):
    """환경변수 후보 이름들 중 처음으로 값이 있는 것을 돌려준다."""
    for name in names:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return default


# 텔레그램 봇 토큰 — @BotFather 발급, 노출 시 /revoke로 재발급
TELEGRAM_TOKEN = _secret(
    "ORION_TELEGRAM_BOT_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_TOKEN",
)

# 알림을 받는 채팅 ID (비밀키 아님)
TELEGRAM_CHAT_ID = _secret(
    "ORION_TELEGRAM_CHAT_ID",
    "TELEGRAM_CHAT_ID",
    default="1648839639",
)

# DART 오픈API 키 — https://opendart.fss.or.kr 에서 발급
DART_API_KEY = _secret(
    "ORION_DART_API_KEY",
    "DART_API_KEY",
)

# OpenAI API 키 — Streamlit 학습 앱(study_app.py)에서만 사용
OPENAI_API_KEY = _secret(
    "ORION_OPENAI_API_KEY",
    "OPENAI_API_KEY",
)

# 예전 코드 호환용 별칭
TOKEN = TELEGRAM_TOKEN

TOP_THEME_COUNT = 3
TOP_STOCK_COUNT = 3

MIN_THEME_SCORE = 20
MIN_TRADING_VALUE = 10_000_000_000

# 52주 고점 대비 낙폭이 이 값(%) 이하이면 추천에서 제외하고 '관찰 목록'에만 남긴다.
# 제외된 종목은 ranked·selected_count·점수에 포함되지 않는다.
DRAWDOWN_WATCH_GAP = -60
# 텔레그램에 표시할 관찰 종목 최대 개수(전체는 analysis_status에 보존)
DRAWDOWN_WATCH_LIMIT = 5
# 추격매수 필터: 발송(평가) 시점 등락률이 이 값(%) 이상이면 정식 추천 대신
# '이미 급등 · 관찰'로 분리한다(market_engine의 '급등 강세' +7% 기준과 같은 선).
CHASE_FILTER_CHANGE_RATE = 7.0
# 텔레그램에 표시할 '이미 급등 · 관찰' 종목 최대 개수
CHASE_WATCH_LIMIT = 5
# 거래대금 하드 게이트 기준(원)
MARKET_MIN_TRADING_VALUE = 30_0000_0000

DATA_DIR = "data"


def missing_secrets():
    """값이 비어 있는 필수 비밀값의 환경변수 이름 목록 (진단·로그용)."""
    missing = []
    if not TELEGRAM_TOKEN:
        missing.append("ORION_TELEGRAM_BOT_TOKEN")
    if not DART_API_KEY:
        missing.append("ORION_DART_API_KEY")
    return missing
