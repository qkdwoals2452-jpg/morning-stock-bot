"""섹터 쏠림 레이더 — 08:00 KST 아침 브리핑에 붙는 '어제의 쏠림' 카드.

기존 추천 점수·순위·원장(data/history.json, data/rejected_candidates.json)과 완전히
분리된 관측 라인이다(score_effect = 0). 테마 유니버스(사이버보안 23종목, 방산·드론
21종목, 반도체·HBM 20종목, 전력 인프라 20종목, 바이오·신약 20종목)의 어제 정규장 일봉·거래대금·외국인/기관 수급·촉매 뉴스를 모아, 아래 6개 발화 조건을
모두 만족할 때만 카드 한 장을 만든다. 조건을 하나라도 못 채우면 카드 대신 로그 요약만
남기고 아침 브리핑은 건드리지 않는다.

발화 조건 (전부 충족 시 triggered=True):
  1. 브레드스  : +5% 이상 상승 종목 비율 >= 35% (평가 가능한 종목 기준)
  2. 평균 등락 : 테마 평균 등락률 >= +3.0%
  3. 거래대금  : 테마 합산 거래대금 >= 직전 20거래일 평균 x 2.0
                 또는 대장주(거래대금 상위 3) 중 하나 >= 20거래일 평균 x 3.0
  4. 리더십    : +10% 이상 상승 종목 >= 1개
  5. 수급 확인 : (조회 성공 시) 상위 3종목의 (기관+외국인) 합계 순매수 > 0
  6. 촉매 뉴스 : 최근 36시간 수집 기사에서 테마 키워드 매칭 >= 2건

조건 보류(held) 정책 — 정직하게 표시하고 봇이 멈추지 않게 한다:
  - 수급 API 실패/부분 실패: 상위 3종목 수급을 모두 확인하지 못하면 그 종목 묶음의
    수급은 'unverified_supply=True'로 표시하고, 수급 조건은 보류(None)한다. 즉 수급
    때문에 발화가 막히거나 통과하지 않고, 다른 조건만으로 판정한 뒤 카드에
    '수급 미확인'을 적는다. 조회가 성공한 경우에만 합계 > 0을 조건으로 강제한다.
  - 촉매 뉴스: 기본(require_catalyst=True)은 2건 미만이면 발화하지 않는다.
    디버그용 require_catalyst=False에서는 촉매 조건을 보류(None)하고
    'catalyst_unconfirmed=True'로 표시해 수치 쏠림만 따로 확인할 수 있다.

추격 주의 배지: 대장주(거래대금 상위 3)가 당일 상한가(>= +29.5%)이거나 5거래일
누적 >= +40%, 60일 저점 대비 >= +100%이거나 최근 기사 제목에서 투자경고 키워드가
잡히면 붙인다.

추격 등급(개편안 C, 관측·표시용 score_effect=0): 대장주마다
  FIRST_IGNITION(🟢 초기 점화) / EXTENDED(🟡 추세 연장) / EXHAUSTED(🔴 과열·추격 주의)
등급과 지속성 태그(SUSTAINED / SINGLE_SPIKE / UNKNOWN), 거래대금·거래량 20일 배수를
계산해 카드에 표시한다. 추천 점수·순위·원장과는 무관하다.
"""
import html
import math
import os
import re
from collections import Counter
from datetime import date, datetime, time, timedelta
from statistics import mean
from zoneinfo import ZoneInfo

import requests

from chart_engine import (
    HEADERS as CHART_HEADERS,
    _normalize_price_history,
    _regular_session_rows,
    get_price_history,
)
from event_understanding_engine import (
    is_cyber_incident_noise_title,
    is_defense_event_noise_title,
    strip_newsletter_addendum,
)
from pre_news_activity_engine import parse_timestamp
from theme_engine import (
    BIO_CATALYST_KEYWORDS,
    BIO_EXCLUDE_TITLE_TERMS,
    CYBER_SECURITY_CATALYST_KEYWORDS,
    CYBER_SECURITY_EXCLUDE_TITLE_TERMS,
    DEFENSE_DRONE_CATALYST_KEYWORDS,
    DEFENSE_DRONE_EXCLUDE_TITLE_TERMS,
    POWER_INFRA_CATALYST_KEYWORDS,
    POWER_INFRA_EXCLUDE_TITLE_TERMS,
    SEMICONDUCTOR_CATALYST_KEYWORDS,
    SEMICONDUCTOR_EXCLUDE_TITLE_TERMS,
)

SEOUL = ZoneInfo("Asia/Seoul")
HEADERS = {"User-Agent": "Mozilla/5.0"}

ENABLED_ENV = "ORION_SECTOR_RADAR_ENABLED"

# ---------------------------------------------------------------- 발화 임계값
BASELINE_SESSIONS = 20          # 직전 20거래일 평균 거래대금
BREADTH_UP_THRESHOLD = 5.0      # '+5% 이상' 상승 종목
BREADTH_RATIO_MIN = 0.35        # 종목 비율 35%
AVERAGE_CHANGE_MIN = 3.0        # 테마 평균 등락률 +3.0%
VALUE_MULTIPLE_MIN = 2.0        # 테마 합산 거래대금 배수
LEADER_VALUE_MULTIPLE_MIN = 3.0 # 대장주 거래대금 배수
GAIN10_THRESHOLD = 10.0         # '+10% 이상' 상승 종목
GAIN10_COUNT_MIN = 1
CATALYST_MIN_COUNT = 2
CATALYST_WINDOW_HOURS = 36
LEADER_COUNT = 3

# 추격 주의 배지 기준
LIMIT_UP_THRESHOLD = 29.5       # KRX 상한가(+30%) 근사
RUN5_CHASE_THRESHOLD = 40.0     # 5거래일 누적 +40%
FROM_LOW60_CHASE_THRESHOLD = 100.0  # 60일 저점 대비 +100%

# 추격 등급(개편안 C) — 관측·표시용, 추천 점수에는 반영하지 않는다(score_effect=0).
CHASE_FIRST_IGNITION = "FIRST_IGNITION"
CHASE_EXTENDED = "EXTENDED"
CHASE_EXHAUSTED = "EXHAUSTED"
CHASE_UNCLASSIFIED = "UNCLASSIFIED"
CHASE_STAGE_LABELS = {
    CHASE_FIRST_IGNITION: "🟢 초기 점화",
    CHASE_EXTENDED: "🟡 추세 연장",
    CHASE_EXHAUSTED: "🔴 과열·추격 주의",
    CHASE_UNCLASSIFIED: "⚪ 관찰",
}
CHASE_SUMMARY_WORDS = {
    CHASE_FIRST_IGNITION: "🟢 초기 점화 우세",
    CHASE_EXTENDED: "🟡 추세 연장 우세",
    CHASE_EXHAUSTED: "🔴 과열 우세",
    CHASE_UNCLASSIFIED: "⚪ 관찰",
}
IGNITION_RUN5_MAX = 25.0            # 초기 점화: 5일 누적 < +25%
IGNITION_FROM_LOW60_MAX = 60.0      # 초기 점화: 60일 저점 대비 < +60%
IGNITION_VALUE_MULTIPLE_MIN = 2.0   # 초기 점화: 거래대금 배수 >= 2.0배
EXTENDED_RUN5_MIN = 25.0            # 추세 연장: 5일 누적 25%~40%
EXTENDED_FROM_LOW60_MIN = 60.0      # 추세 연장: 60일 저점 대비 60%~100%
NEAR_LIMIT_UP_MIN = 20.0            # 추세 연장: 상한가 직전 +20%~+29.4%

# 지속성 태그 (D+1 지속 vs 단발 급등)
PERSISTENCE_SUSTAINED = "SUSTAINED"
PERSISTENCE_SINGLE_SPIKE = "SINGLE_SPIKE"
PERSISTENCE_UNKNOWN = "UNKNOWN"
PERSISTENCE_LABELS = {
    PERSISTENCE_SUSTAINED: "연속 2일↑ 지속(SUSTAINED)",
    PERSISTENCE_SINGLE_SPIKE: "단발 급등·되돌림 주의(SINGLE_SPIKE)",
    PERSISTENCE_UNKNOWN: "지속성 미확인(UNKNOWN)",
}
PERSISTENCE_VALUE_RETENTION = 0.5   # 당일 거래대금 >= 전일의 50%면 '유지'
SINGLE_SPIKE_SURGE_PCT = 10.0       # 단발 급등으로 볼 당일 상승률
UPPER_SHADOW_RATIO_PCT = 5.0        # 고가 대비 종가가 5% 이상 낮으면 윗꼬리

# 종목 데이터가 너무 비면 판정하지 않는다.
MIN_COVERAGE_RATIO = 0.5

NAVER_STOCK_URL = "https://m.stock.naver.com/domestic/stock/{code}/total"
NAVER_TREND_URL = "https://m.stock.naver.com/api/stock/{code}/trend"

# 테마 유니버스. 새 테마는 같은 모양의 항목을 추가한다.
# stocks 순서·구성은 work/orion-ahnlab-analysis.md §6 '사이버보안 23종목' 그대로다.
THEME_UNIVERSES: dict[str, dict] = {
    "cyber_security": {
        "name": "사이버보안",
        "stocks": [
            {"name": "안랩", "code": "053800"},
            {"name": "지니언스", "code": "263860"},
            {"name": "파수AI", "code": "150900"},
            {"name": "이글루", "code": "067920"},
            {"name": "라온시큐어", "code": "042510"},
            {"name": "엑스게이트", "code": "356680"},
            {"name": "윈스테크넷", "code": "136540"},
            {"name": "모니터랩", "code": "434480"},
            {"name": "샌즈랩", "code": "411080"},
            {"name": "한싹", "code": "430690"},
            {"name": "SGA솔루션즈", "code": "184230"},
            {"name": "드림시큐리티", "code": "203650"},
            {"name": "휴네시온", "code": "290270"},
            {"name": "한국정보인증", "code": "053300"},
            {"name": "아우토크립트", "code": "331740"},
            {"name": "페스카로", "code": "0015S0"},
            {"name": "한국전자인증", "code": "041460"},
            {"name": "파이오링크", "code": "170790"},
            {"name": "수산아이앤티", "code": "050960"},
            {"name": "트루엔", "code": "417790"},
            {"name": "시큐레터", "code": "418250"},
            {"name": "엔키화이트햇", "code": "0091L0"},
            {"name": "써니전자", "code": "004770"},
        ],
        # 촉매 뉴스 키워드(제목 + 요약 스니펫에서 찾는다).
        # theme_engine의 공용 사전을 그대로 쓴다(INCIDENT 사건 판별과 같은 단어).
        "catalyst_keywords": CYBER_SECURITY_CATALYST_KEYWORDS,
        # 시황 기사('특징주', '급등' 등)와 정치 테마는 촉매로 세지 않는다.
        "catalyst_exclude_title_terms": CYBER_SECURITY_EXCLUDE_TITLE_TERMS,
        # 투자경고·투자주의 지정 관련 기사 제목에서 추격 주의 배지를 띄운다.
        "chase_warning_terms": ("투자경고", "투자주의종목", "투자경고종목"),
    },
    "defense_drone": {
        "name": "방산·드론",
        # 2026-12-29 기준 data/krx_stocks.json에 존재하는 종목코드·종목명만 수록했다.
        # 방산 대장주 + 드론·대드론·우주·국방 R&D 핵심 바스켓 21종목.
        "stocks": [
            {"name": "한화시스템", "code": "272210"},
            {"name": "한화에어로스페이스", "code": "012450"},
            {"name": "현대로템", "code": "064350"},
            {"name": "한국항공우주", "code": "047810"},
            {"name": "LIG디펜스앤에어로스페이스", "code": "079550"},
            {"name": "한화오션", "code": "042660"},
            {"name": "풍산", "code": "103140"},
            {"name": "SNT다이내믹스", "code": "003570"},
            {"name": "빅텍", "code": "065450"},
            {"name": "스페코", "code": "013810"},
            {"name": "퍼스텍", "code": "010820"},
            {"name": "코츠테크놀로지", "code": "448710"},
            {"name": "제노코", "code": "361390"},
            {"name": "쎄트렉아이", "code": "099320"},
            {"name": "RFHIC", "code": "218410"},
            {"name": "아이쓰리시스템", "code": "214430"},
            {"name": "AP위성", "code": "211270"},
            {"name": "인텔리안테크", "code": "189300"},
            {"name": "켄코아에어로스페이스", "code": "274090"},
            {"name": "휴니드테크놀러지스", "code": "005870"},
            {"name": "니어스랩", "code": "417030"},
        ],
        # 촉매 뉴스 키워드(제목 + 요약 스니펫에서 찾는다). theme_engine 공용 사전을 그대로 쓴다.
        "catalyst_keywords": DEFENSE_DRONE_CATALYST_KEYWORDS,
        # 시황('특징주', '급등')·칼럼·전망·회고·소비자 드론 제품 기사는 촉매로 세지 않는다.
        "catalyst_exclude_title_terms": DEFENSE_DRONE_EXCLUDE_TITLE_TERMS,
        # 군사·국방 사건 판별과 같은 노이즈 필터(의견·칼럼·MOU·소비자 제품·해설 제외).
        "catalyst_noise_filter": is_defense_event_noise_title,
        # 투자경고·투자주의 지정 관련 기사 제목에서 추격 주의 배지를 띄운다.
        "chase_warning_terms": ("투자경고", "투자주의종목", "투자경고종목"),
    },
    "semiconductor": {
        "name": "반도체·HBM",
        # 2026-12-30 기준 data/krx_stocks.json에 존재하는 종목코드·종목명만 수록했다.
        # ★ 삼성전자(005930)·SK하이닉스(000660)는 바스켓에서 제외한다(초대형주 제외 규칙).
        #   두 종목 뉴스는 촉매(신호탄) 키워드로만 쓰고, 실제로 띄우는 건 HBM·소부장
        #   중소형·섹터 대장주 20종목이다.
        "stocks": [
            {"name": "한미반도체", "code": "042700"},
            {"name": "이수페타시스", "code": "007660"},
            {"name": "리노공업", "code": "058470"},
            {"name": "HPSP", "code": "403870"},
            {"name": "가온칩스", "code": "399720"},
            {"name": "주성엔지니어링", "code": "036930"},
            {"name": "원익IPS", "code": "240810"},
            {"name": "테스", "code": "095610"},
            {"name": "유진테크", "code": "084370"},
            {"name": "피에스케이", "code": "319660"},
            {"name": "디아이", "code": "003160"},
            {"name": "하나마이크론", "code": "067310"},
            {"name": "두산테스나", "code": "131970"},
            {"name": "파두", "code": "440110"},
            {"name": "오픈엣지테크놀로지", "code": "394280"},
            {"name": "제주반도체", "code": "080220"},
            {"name": "동진쎄미켐", "code": "005290"},
            {"name": "솔브레인", "code": "357780"},
            {"name": "에스티아이", "code": "039440"},
            {"name": "와이씨", "code": "232140"},
        ],
        # 촉매 뉴스 키워드(제목 + 요약 스니펫에서 찾는다). theme_engine 공용 사전을 그대로 쓴다.
        # HBM4E·SK Hynix·삼성전자·Nvidia 같은 대형주 뉴스가 소부장 쏠림의 신호탄이 된다.
        "catalyst_keywords": SEMICONDUCTOR_CATALYST_KEYWORDS,
        # 시황·칼럼·전망·추천·회고 + 스마트폰·가전(삼성전자 소비자 제품) 기사는 촉매로 세지 않는다.
        "catalyst_exclude_title_terms": SEMICONDUCTOR_EXCLUDE_TITLE_TERMS,
        # 투자경고·투자주의 지정 관련 기사 제목에서 추격 주의 배지를 띄운다.
        "chase_warning_terms": ("투자경고", "투자주의종목", "투자경고종목"),
    },
    "power_infra": {
        "name": "전력 인프라",
        # 2026-12-30 기준 data/krx_stocks.json에 존재하는 종목코드·종목명만 수록했다.
        # 변압기·전선·전력기기·원전및원자력설비 20종목(한국전력공사·삼성전자·SK하이닉스 제외).
        "stocks": [
            {"name": "HD현대일렉트릭", "code": "267260"},
            {"name": "효성중공업", "code": "298040"},
            {"name": "엘에스일렉트릭", "code": "010120"},
            {"name": "LS", "code": "006260"},
            {"name": "대한전선", "code": "001440"},
            {"name": "제룡전기", "code": "033100"},
            {"name": "산일전기", "code": "062040"},
            {"name": "일진전기", "code": "103590"},
            {"name": "가온전선", "code": "000500"},
            {"name": "대원전선", "code": "006340"},
            {"name": "두산에너빌리티", "code": "034020"},
            {"name": "한전기술", "code": "052690"},
            {"name": "한전KPS", "code": "051600"},
            {"name": "우진", "code": "105840"},
            {"name": "보성파워텍", "code": "006910"},
            {"name": "서전기전", "code": "189860"},
            {"name": "일진파워", "code": "094820"},
            {"name": "광명전기", "code": "017040"},
            {"name": "한전산업", "code": "130660"},
            {"name": "피앤씨테크", "code": "237750"},
        ],
        # 촉매 뉴스 키워드. 변압기·초고압·전력망·HVDC·SMR·원전·수주·북미·한전 등.
        "catalyst_keywords": POWER_INFRA_CATALYST_KEYWORDS,
        # 시황·칼럼·전망·추천·회고 기사는 촉매로 세지 않는다.
        "catalyst_exclude_title_terms": POWER_INFRA_EXCLUDE_TITLE_TERMS,
        "chase_warning_terms": ("투자경고", "투자주의종목", "투자경고종목"),
    },
    "bio": {
        "name": "바이오·신약",
        # 2026-12-30 기준 data/krx_stocks.json에 존재하는 종목코드·종목명만 수록했다.
        # 바이오 플랫폼·항암·비만(GLP-1)·기술수출 20종목.
        "stocks": [
            {"name": "알테오젠", "code": "196170"},
            {"name": "리가켐바이오", "code": "141080"},
            {"name": "에이비엘바이오", "code": "298380"},
            {"name": "한미약품", "code": "128940"},
            {"name": "유한양행", "code": "000100"},
            {"name": "HLB", "code": "028300"},
            {"name": "보로노이", "code": "310210"},
            {"name": "올릭스", "code": "226950"},
            {"name": "펩트론", "code": "087010"},
            {"name": "디앤디파마텍", "code": "347850"},
            {"name": "삼천당제약", "code": "000250"},
            {"name": "오스코텍", "code": "039200"},
            {"name": "에이프릴바이오", "code": "397030"},
            {"name": "지아이이노베이션", "code": "358570"},
            {"name": "HK이노엔", "code": "195940"},
            {"name": "에스케이바이오팜", "code": "326030"},
            {"name": "지투지바이오", "code": "456160"},
            {"name": "인벤티지랩", "code": "389470"},
            {"name": "에스티팜", "code": "237690"},
            {"name": "차바이오텍", "code": "085660"},
        ],
        # 촉매 뉴스 키워드. 기술수출·라이선스 아웃·임상·FDA/EMA 허가·비만·GLP-1·ADC·항암 등.
        "catalyst_keywords": BIO_CATALYST_KEYWORDS,
        # 시황·칼럼·전망·추천·회고 + 미용·건강기능식품 제목은 촉매로 세지 않는다.
        "catalyst_exclude_title_terms": BIO_EXCLUDE_TITLE_TERMS,
        "chase_warning_terms": ("투자경고", "투자주의종목", "투자경고종목"),
    },
}


# ---------------------------------------------------------------- 숫자·시각 유틸
def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _to_number(value):
    """',' '+' '%'가 섞인 문자열(네이버 수급 응답)까지 숫자로 바꾼다."""
    number = _finite_number(value)
    if number is not None:
        return float(number)
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(str(value).replace(",", "").replace("%", "").replace("+", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _as_seoul_time(now):
    if now is None:
        return datetime.now(SEOUL)
    if now.tzinfo is None:
        raise ValueError("섹터 레이더 기준시각에 시간대 필요")
    return now.astimezone(SEOUL)


def _cutoff_date(now):
    """chart_engine과 같은 규칙: 15:30 KST 전이면 당일을 빼고 어제까지가 완료 거래일이다."""
    today = now.date()
    return today if now.time() >= time(15, 30) else today - timedelta(days=1)


def sector_radar_enabled(value=None):
    """환경변수 ORION_SECTOR_RADAR_ENABLED(기본 '1') 해석."""
    if value is None:
        value = os.environ.get(ENABLED_ENV, "1")
    return str(value).strip().lower() not in ("0", "false", "no", "off")


# ---------------------------------------------------------------- 일봉 정리
def _normalize_bars(rows):
    """일봉을 날짜 오름차순 {'date','close','volume'}로 정리한다. 모호한 행은 버린다."""
    by_date = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        raw_day = str(row.get("date") or row.get("localDate") or "").strip()
        if re.fullmatch(r"[0-9]{8}", raw_day):
            day = f"{raw_day[:4]}-{raw_day[4:6]}-{raw_day[6:8]}"
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_day):
            day = raw_day
        else:
            continue
        close = _to_number(row.get("close"))
        volume = _to_number(row.get("volume", row.get("vol")))
        if close is None or close <= 0 or volume is None or volume < 0:
            continue
        bar = {"date": day, "close": close, "volume": volume}
        high = _to_number(row.get("high"))
        if high is not None and high >= close:
            bar["high"] = high
        by_date[day] = bar
    return [by_date[day] for day in sorted(by_date)]


def _signal_date(histories):
    """가장 최근 완료 거래일. 여러 종목의 마지막 날짜 중 가장 많이 겹치는 날을 쓴다."""
    counts = Counter()
    for bars in histories.values():
        if bars:
            counts[bars[-1]["date"]] += 1
    if not counts:
        return None
    return sorted(counts.items(), key=lambda item: (item[1], item[0]), reverse=True)[0][0]


def _is_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _stock_snapshot(name, code, bars, index):
    """신호일(index) 기준 등락률·거래대금 배수·5일 누적·60일 저점 대비를 계산한다."""
    close = bars[index]["close"]
    volume = bars[index]["volume"]
    previous = bars[index - 1]["close"] if index >= 1 else None
    change_rate = round((close / previous - 1) * 100, 2) if previous else None
    trading_value = close * volume

    baseline = None
    volume_baseline = None
    if index >= BASELINE_SESSIONS:
        window = bars[index - BASELINE_SESSIONS:index]
        baseline = mean(bar["close"] * bar["volume"] for bar in window)
        if baseline <= 0:
            baseline = None
        volume_baseline = mean(bar["volume"] for bar in window)
        if volume_baseline <= 0:
            volume_baseline = None
    value_multiple = round(trading_value / baseline, 2) if baseline else None
    volume_multiple = round(volume / volume_baseline, 2) if volume_baseline else None

    run_5d = (round((close / bars[index - 5]["close"] - 1) * 100, 1)
              if index >= 5 and bars[index - 5]["close"] else None)
    lows = [bar["close"] for bar in bars[max(0, index - 59):index + 1]]
    low_60d = min(lows) if lows else None
    from_low_60d = round((close / low_60d - 1) * 100, 1) if low_60d else None
    persistence = classify_persistence(bars, index)

    return {
        "name": name,
        "code": code,
        "date": bars[index]["date"],
        "close": round(close, 4),
        "volume": volume,
        "change_rate": change_rate,
        "trading_value": trading_value,
        "baseline_avg_trading_value": baseline,
        "value_multiple": value_multiple,
        "baseline_avg_volume": volume_baseline,
        "volume_multiple": volume_multiple,
        "run_5d": run_5d,
        "low_60d": round(low_60d, 4) if low_60d else None,
        "from_low_60d": from_low_60d,
        "is_limit_up": change_rate is not None and change_rate >= LIMIT_UP_THRESHOLD,
        "supply": None,
        "persistence_tag": persistence["tag"],
        "persistence_label": persistence["label"],
        "persistence_reasons": persistence["reasons"],
    }


# ---------------------------------------------------------------- 추격 등급·지속성
def chase_stage_label(stage):
    return CHASE_STAGE_LABELS.get(stage, CHASE_STAGE_LABELS[CHASE_UNCLASSIFIED])


def classify_chase_stage(*, change_rate, run_5d, from_low_60d, value_multiple,
                         supply=None, warning=False):
    """추격 등급(초기 점화 / 추세 연장 / 과열·추격 주의)을 판정한다.

    - EXHAUSTED : 당일 상한가(>= +29.5%) OR 5일 누적 >= +40% OR 60일 저점 대비 >= +100%
                  OR 투자경고·투자주의 키워드 감지
    - EXTENDED  : 5일 누적 25%~40% OR 60일 저점 대비 60%~100% OR 상한가 직전(+20%~+29.4%)
    - FIRST_IGNITION : 5일 누적 < +25%, 60일 저점 대비 < +60%, 상한가 아님, 투자경고 아님,
                  거래대금 배수 >= 2.0배, (수급이 확인된 경우) 기관+외국인 순매수 > 0
    - UNCLASSIFIED(⚪ 관찰) : 위 어느 것도 아니거나 판정에 필요한 값이 없는 경우

    supply(기관·외국인 순매수)가 없으면 수급 조건은 보류하고 나머지 조건으로 판정한다.
    반환: {"stage", "label", "reasons"}
    """
    exhausted = []
    if _is_number(change_rate) and change_rate >= LIMIT_UP_THRESHOLD:
        exhausted.append(f"당일 상한가(+{change_rate:.2f}%)")
    if _is_number(run_5d) and run_5d >= RUN5_CHASE_THRESHOLD:
        exhausted.append(f"5일 누적 +{run_5d:.1f}%")
    if _is_number(from_low_60d) and from_low_60d >= FROM_LOW60_CHASE_THRESHOLD:
        exhausted.append(f"60일 저점 대비 +{from_low_60d:.0f}%")
    if warning:
        exhausted.append("투자경고·투자주의 키워드 감지")
    if exhausted:
        return {"stage": CHASE_EXHAUSTED, "label": chase_stage_label(CHASE_EXHAUSTED),
                "reasons": exhausted}

    extended = []
    if _is_number(run_5d) and EXTENDED_RUN5_MIN <= run_5d < RUN5_CHASE_THRESHOLD:
        extended.append(f"5일 누적 +{run_5d:.1f}% (25~40% 구간)")
    if _is_number(from_low_60d) and EXTENDED_FROM_LOW60_MIN <= from_low_60d < FROM_LOW60_CHASE_THRESHOLD:
        extended.append(f"60일 저점 대비 +{from_low_60d:.1f}% (60~100% 구간)")
    if _is_number(change_rate) and NEAR_LIMIT_UP_MIN <= change_rate < LIMIT_UP_THRESHOLD:
        extended.append(f"상한가 직전(+{change_rate:.2f}%)")
    if extended:
        return {"stage": CHASE_EXTENDED, "label": chase_stage_label(CHASE_EXTENDED),
                "reasons": extended}

    missing = [name for name, value in (("5일 누적", run_5d), ("60일 저점 대비", from_low_60d),
                                        ("당일 등락", change_rate), ("거래대금 배수", value_multiple))
               if not _is_number(value)]
    if missing:
        return {"stage": CHASE_UNCLASSIFIED, "label": chase_stage_label(CHASE_UNCLASSIFIED),
                "reasons": [f"{name} 확인불가" for name in missing]}

    if value_multiple < IGNITION_VALUE_MULTIPLE_MIN:
        return {"stage": CHASE_UNCLASSIFIED, "label": chase_stage_label(CHASE_UNCLASSIFIED),
                "reasons": [f"거래대금 배수 {value_multiple:.2f}배 (기준 {IGNITION_VALUE_MULTIPLE_MIN:.1f}배 미달)"]}

    supply_net = None
    if isinstance(supply, dict) and _is_number(supply.get("foreign_net")) \
            and _is_number(supply.get("institution_net")):
        supply_net = supply["foreign_net"] + supply["institution_net"]
    if supply_net is not None and supply_net <= 0:
        return {"stage": CHASE_UNCLASSIFIED, "label": chase_stage_label(CHASE_UNCLASSIFIED),
                "reasons": [f"기관+외국인 순매도 {supply_net:+,}주"]}

    reasons = [f"5일 누적 {run_5d:+.1f}%", f"60일 저점 대비 +{from_low_60d:.1f}%",
               f"거래대금 {value_multiple:.2f}배"]
    reasons.append(f"기관+외국인 순매수 {supply_net:+,}주" if supply_net is not None else "수급 미확인")
    return {"stage": CHASE_FIRST_IGNITION, "label": chase_stage_label(CHASE_FIRST_IGNITION),
            "reasons": reasons}


def persistence_label(tag):
    return PERSISTENCE_LABELS.get(tag, PERSISTENCE_LABELS[PERSISTENCE_UNKNOWN])


def classify_persistence(bars, index, *, previous_record=None):
    """D+1 지속성 태그: SUSTAINED(연속 2일↑ 양봉·거래대금 유지) /
    SINGLE_SPIKE(단발 급등·윗꼬리·되돌림 주의) / UNKNOWN.

    previous_record: 직전 거래일 레이더 기록({'date','change_rate'})가 있으면
    이전 거래일이 없는 일봉에서도 전일 등락을 보완한다.
    """
    def result(tag, reasons):
        return {"tag": tag, "label": persistence_label(tag), "reasons": reasons}

    if not bars or not isinstance(index, int) or index < 1 or index >= len(bars):
        return result(PERSISTENCE_UNKNOWN, ["이전 거래일 없음"])
    today, prev = bars[index], bars[index - 1]
    today_close, prev_close = _to_number(today.get("close")), _to_number(prev.get("close"))
    if not today_close or not prev_close:
        return result(PERSISTENCE_UNKNOWN, ["종가 확인불가"])
    today_change = round((today_close / prev_close - 1) * 100, 2)
    prev_change = None
    if index >= 2 and _to_number(bars[index - 2].get("close")):
        prev_change = round((prev_close / bars[index - 2]["close"] - 1) * 100, 2)
    elif isinstance(previous_record, dict) and previous_record.get("date") == prev.get("date") \
            and _is_number(previous_record.get("change_rate")):
        prev_change = float(previous_record["change_rate"])

    today_value = today_close * _to_number(today.get("volume")) if _is_number(today.get("volume")) else None
    prev_volume = _to_number(prev.get("volume"))
    prev_value = prev_close * prev_volume if _is_number(prev_volume) else None
    high = _to_number(today.get("high"))
    upper_shadow = round((high - today_close) / today_close * 100, 2) if high and high >= today_close else None

    if upper_shadow is not None and upper_shadow >= UPPER_SHADOW_RATIO_PCT \
            and today_change >= SINGLE_SPIKE_SURGE_PCT:
        return result(PERSISTENCE_SINGLE_SPIKE,
                      [f"당일 +{today_change:.2f}% 급등 후 윗꼬리 -{upper_shadow:.1f}%"])
    if prev_change is not None and today_change > 0 and prev_change > 0 \
            and today_value and prev_value and today_value >= prev_value * PERSISTENCE_VALUE_RETENTION:
        return result(PERSISTENCE_SUSTAINED,
                      [f"2일 연속 상승({prev_change:+.2f}% → {today_change:+.2f}%)", "거래대금 유지"])
    if prev_change is not None and prev_change <= 0 and today_change >= SINGLE_SPIKE_SURGE_PCT:
        return result(PERSISTENCE_SINGLE_SPIKE,
                      [f"전일 보합·하락 뒤 당일 +{today_change:.2f}% 단발 급등"])
    if prev_change is not None and prev_change >= SINGLE_SPIKE_SURGE_PCT and today_change < 0:
        return result(PERSISTENCE_SINGLE_SPIKE,
                      [f"전일 +{prev_change:.2f}% 급등 뒤 당일 {today_change:.2f}% 되돌림"])
    return result(PERSISTENCE_UNKNOWN, ["연속성 근거 부족"])


def summarize_chase_stages(leaders):
    """대장주 추격 등급 분포와 섹터 종합 등급(가장 위험한 등급 기준)."""
    counts = {CHASE_FIRST_IGNITION: 0, CHASE_EXTENDED: 0, CHASE_EXHAUSTED: 0,
              CHASE_UNCLASSIFIED: 0}
    for leader in leaders or []:
        stage = leader.get("chase_stage") if isinstance(leader, dict) else None
        if stage in counts:
            counts[stage] += 1
    if counts[CHASE_EXHAUSTED]:
        overall = CHASE_EXHAUSTED
    elif counts[CHASE_EXTENDED]:
        overall = CHASE_EXTENDED
    elif counts[CHASE_FIRST_IGNITION]:
        overall = CHASE_FIRST_IGNITION
    else:
        overall = CHASE_UNCLASSIFIED
    return {"overall": overall, "label": CHASE_SUMMARY_WORDS[overall], "counts": counts}


# ---------------------------------------------------------------- 수급(네이버)
def parse_supply_rows(payload):
    """네이버 모바일 trend 응답을 날짜 오름차순 수급 행으로 바꾼다."""
    if not isinstance(payload, list):
        return []
    by_date = {}
    for row in payload:
        if not isinstance(row, dict):
            continue
        raw_day = str(row.get("bizdate") or "").strip()
        if not re.fullmatch(r"[0-9]{8}", raw_day):
            continue
        foreign = _to_number(row.get("foreignerPureBuyQuant"))
        institution = _to_number(row.get("organPureBuyQuant"))
        if foreign is None or institution is None:
            continue
        individual = _to_number(row.get("individualPureBuyQuant"))
        ratio = _to_number(row.get("foreignerHoldRatio"))
        by_date[raw_day] = {
            "date": raw_day,
            "foreign_net": int(round(foreign)),
            "institution_net": int(round(institution)),
            "individual_net": int(round(individual)) if individual is not None else None,
            "foreign_hold_ratio": ratio,
        }
    return [by_date[day] for day in sorted(by_date)]


def fetch_supply_trend(code, *, timeout=(5, 10)):
    """외국인·기관·개인 순매수(네이버 모바일 trend). 실패는 빈 목록과 로그."""
    if not isinstance(code, str) or not re.fullmatch(r"[0-9A-Z]{6}", code) or code == "000000":
        return []
    try:
        res = requests.get(NAVER_TREND_URL.format(code=code),
                           params={"pageSize": 20, "page": 1},
                           headers=HEADERS, timeout=timeout)
        res.raise_for_status()
        rows = parse_supply_rows(res.json())
        print("SECTOR RADAR SUPPLY:", code, len(rows), rows[-1]["date"] if rows else "")
        return rows
    except Exception as exc:
        print("SECTOR RADAR SUPPLY ERROR:", code, type(exc).__name__)
        return []


def supply_for_date(rows, signal):
    """수급 행 목록에서 기준일('YYYY-MM-DD' 또는 'YYYYMMDD') 행을 찾는다. 없으면 None."""
    if not rows or not signal:
        return None
    compact = str(signal).replace("-", "")
    for row in rows:
        if isinstance(row, dict) and str(row.get("date")) == compact:
            return row
    return None


_supply_for_date = supply_for_date


# ---------------------------------------------------------------- 일봉 수집
def _fetch_alnum_yahoo_history(code, *, now):
    """신규 상장 알파뉴메릭 코드(예: 0091L0)용 Yahoo 정규장 일봉.

    chart_engine.get_price_history는 6자리 숫자 코드만 받으므로, 같은 Yahoo 요청·
    같은 정규장 검증(_regular_session_rows/_normalize_price_history)을 그대로 쓴다.
    """
    now = _as_seoul_time(now)
    end = now.date()
    start = end - timedelta(days=400)
    cutoff = _cutoff_date(now)
    params = {
        "period1": int(datetime.combine(start, time.min, SEOUL).timestamp()),
        "period2": int(datetime.combine(cutoff + timedelta(days=1), time.min, SEOUL).timestamp()),
        "interval": "1d", "includePrePost": "false",
    }
    source = "YAHOO_REGULAR_CLOSE"
    for suffix in (".KQ", ".KS"):
        symbol = code + suffix
        try:
            res = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/" + symbol,
                               params=params, headers=CHART_HEADERS, timeout=7)
            res.raise_for_status()
            raw = _regular_session_rows(res.json(), symbol)
            prices = _normalize_price_history(raw, start, cutoff, source, 260)
            if prices:
                print("SECTOR RADAR HISTORY:", code, symbol, len(prices), prices[-1]["date"])
                return prices
        except Exception as exc:
            print("SECTOR RADAR HISTORY ERROR:", code, suffix, type(exc).__name__)
    return []


def fetch_daily_history(code, *, now=None, cache=None):
    """ORION 기존 소스(Yahoo 정규장 일봉)를 재사용해 종목 일봉을 가져온다."""
    if not isinstance(code, str) or len(code) != 6 or not re.fullmatch(r"[0-9A-Z]{6}", code) \
            or code == "000000":
        return []
    if code.isdigit():
        try:
            return get_price_history(code, now=now, cache=cache)
        except Exception as exc:
            print("SECTOR RADAR HISTORY ERROR:", code, type(exc).__name__)
            return []
    return _fetch_alnum_yahoo_history(code, now=now)


# ---------------------------------------------------------------- 촉매 뉴스
_HYPHEN_PATTERN = re.compile(r"[-\u2010-\u2015]")


def _title_has_any(text, terms):
    lowered = str(text or "").lower()
    return [term for term in terms if term and term.lower() in lowered]


def _catalyst_keyword_hits(text, keywords):
    """촉매 키워드 매칭. 'cyber-attack' 같은 붙임표 표기도 같은 말로 본다."""
    hits = _title_has_any(text, keywords)
    if hits:
        return hits
    return _title_has_any(_HYPHEN_PATTERN.sub(" ", str(text or "")), keywords)


def match_catalyst_news(news, theme, now, window_hours=CATALYST_WINDOW_HOURS):
    """최근 window_hours 안의 기사 중 테마 촉매 키워드가 잡히는 기사를 고른다.

    - 시황 기사('특징주', '급등' 등)와 정치 테마 제목은 촉매로 세지 않는다(제목 기준).
    - 보안 제품 광고·홍보와 기부·시상·대회(CSR·행사) 제목도 촉매로 세지 않는다
      (INCIDENT 판별과 같은 노이즈 필터 is_cyber_incident_noise_title).
    - 테마에 catalyst_noise_filter가 있으면 그것도 적용한다(defense_drone은
      is_defense_event_noise_title: 의견·칼럼·해설·전망·회고·MOU·소비자 드론 제품 제외).
    - 본문 대신 RSS 요약(summary)만 있으므로 제목 + 요약 스니펫에서 키워드를 찾는다.
      다만 뉴스레터 곁가지 문장("Plus, ...")은 요약 근거에서 빼고 본다.
    - 게시 시각을 해석할 수 없거나 창 밖이면 세지 않는다.
    - 같은 링크(링크가 없으면 제목)는 한 번만 센다.
    """
    keywords = theme.get("catalyst_keywords") or ()
    exclude_terms = theme.get("catalyst_exclude_title_terms") or ()
    noise_filter = theme.get("catalyst_noise_filter")
    end = now
    start = now - timedelta(hours=window_hours)
    matched, seen = [], set()
    for article in news or []:
        if not isinstance(article, dict):
            continue
        title = str(article.get("title") or "").strip()
        if not title:
            continue
        stamp, _ = parse_timestamp(article.get("published_at"), article.get("source", ""))
        if stamp is None or stamp > end or stamp < start:
            continue
        if _title_has_any(title, exclude_terms):
            continue
        if is_cyber_incident_noise_title(title):
            continue
        if noise_filter is not None and noise_filter(title):
            continue
        summary = strip_newsletter_addendum(article.get("summary") or "")
        hits = _catalyst_keyword_hits(title + " " + summary, keywords)
        if not hits:
            continue
        key = str(article.get("link") or title).strip()
        if key in seen:
            continue
        seen.add(key)
        matched.append({
            "title": title,
            "link": str(article.get("link") or "").strip(),
            "source": str(article.get("source") or ""),
            "market": str(article.get("market") or ""),
            "published_at": stamp.isoformat(),
            "keywords": hits,
        })
    matched.sort(key=lambda item: item["published_at"], reverse=True)
    return matched


def _investment_warning_titles(news, theme, now, window_hours, leader_names):
    """최근 기사 제목에서 투자경고 키워드 + (대장주 이름 또는 테마 키워드)를 찾는다."""
    terms = theme.get("chase_warning_terms") or ()
    keywords = theme.get("catalyst_keywords") or ()
    related_terms = tuple(leader_names) + tuple(keywords)
    start = now - timedelta(hours=window_hours)
    hits, seen = [], set()
    for article in news or []:
        if not isinstance(article, dict):
            continue
        title = str(article.get("title") or "").strip()
        if not title or not _title_has_any(title, terms):
            continue
        if not _title_has_any(title, related_terms):
            continue
        stamp, _ = parse_timestamp(article.get("published_at"), article.get("source", ""))
        if stamp is None or stamp > now or stamp < start:
            continue
        if title in seen:
            continue
        seen.add(title)
        hits.append(title)
    return hits


# ---------------------------------------------------------------- 테마 평가
def _empty_result(theme_key, theme, status, as_of, universe_count, note=None):
    return {
        "theme_key": theme_key,
        "theme_name": theme["name"],
        "score_effect": 0,
        "status": status,
        "as_of": as_of,
        "universe_count": universe_count,
        "evaluated_count": 0,
        "missing": [],
        "breadth": {"up5_count": 0, "up5_ratio": None, "up10_count": 0, "up_count": 0},
        "average_change": None,
        "theme_trading_value": None,
        "theme_baseline_trading_value": None,
        "theme_value_multiple": None,
        "leader_value_multiple": None,
        "leaders": [],
        "supply": {"status": "unavailable", "available": False, "net_sum": None},
        "supply_available": False,
        "unverified_supply": True,
        "catalysts": [],
        "catalyst_count": 0,
        "catalyst_unconfirmed": True,
        "chase_warning": False,
        "chase_reasons": [],
        "chase_summary": None,
        "conditions": {
            "breadth": False, "average": False, "value_multiple": False,
            "gain10": False, "supply": None, "catalyst": None,
        },
        "triggered": False,
        "notes": [note] if note else [],
    }


def evaluate_theme_radar(theme_key, histories, *, supply_provider=None, news=None, now=None,
                         require_catalyst=True, catalyst_window_hours=CATALYST_WINDOW_HOURS):
    """한 테마의 유니버스 일봉을 받아 레이더 판정 결과를 만든다(네트워크 없음).

    histories: {종목코드: [{'date': 'YYYY-MM-DD'|'YYYYMMDD', 'close': ...,
                             'volume': ...}, ...]}
    supply_provider: 종목코드 -> 수급 행 목록(네이버 trend 형식). None이면 수급 미확인.
    """
    theme = THEME_UNIVERSES.get(theme_key)
    if theme is None:
        raise ValueError("알 수 없는 테마: " + str(theme_key))
    now = _as_seoul_time(now)
    cutoff = _cutoff_date(now).isoformat()

    universe = list(theme["stocks"])
    universe_count = len(universe)
    universe_codes = {stock["code"] for stock in universe}
    normalized = {}
    for code, rows in (histories or {}).items():
        if code in universe_codes:
            # 기준시각 이후(미래) 일봉은 판정에 쓰지 않는다.
            normalized[code] = [bar for bar in _normalize_bars(rows) if bar["date"] <= cutoff]
    signal = _signal_date(normalized)

    snapshots, missing = [], []
    for stock in universe:
        bars = normalized.get(stock["code"]) or []
        dates = [bar["date"] for bar in bars]
        if signal is None or signal not in dates:
            reason = "신호일 시세 없음" if bars else "시세 없음"
            missing.append({"code": stock["code"], "name": stock["name"], "reason": reason})
            continue
        index = dates.index(signal)
        if index < 1:
            missing.append({"code": stock["code"], "name": stock["name"], "reason": "이전 거래일 없음"})
            continue
        snapshots.append(_stock_snapshot(stock["name"], stock["code"], bars, index))

    if not snapshots or (universe_count and len(snapshots) / universe_count < MIN_COVERAGE_RATIO):
        result = _empty_result(theme_key, theme, "insufficient_data", signal, universe_count,
                               note="유효 종목 부족")
        result["missing"] = missing
        result["evaluated_count"] = len(snapshots)
        return result

    changes = [snapshot["change_rate"] for snapshot in snapshots
               if snapshot["change_rate"] is not None]
    up5 = [snapshot for snapshot in snapshots
           if snapshot["change_rate"] is not None and snapshot["change_rate"] >= BREADTH_UP_THRESHOLD]
    up10 = [snapshot for snapshot in snapshots
            if snapshot["change_rate"] is not None and snapshot["change_rate"] >= GAIN10_THRESHOLD]
    up = [snapshot for snapshot in snapshots
          if snapshot["change_rate"] is not None and snapshot["change_rate"] > 0]
    evaluated_count = len(snapshots)
    average_change = round(mean(changes), 2) if changes else None
    breadth_ratio = round(len(up5) / evaluated_count, 4) if evaluated_count else None

    theme_trading_value = sum(snapshot["trading_value"] for snapshot in snapshots)
    baseline_eligible = [snapshot for snapshot in snapshots
                         if snapshot["baseline_avg_trading_value"]]
    theme_baseline = (sum(snapshot["baseline_avg_trading_value"] for snapshot in baseline_eligible)
                      if baseline_eligible else None)
    baseline_value = sum(snapshot["trading_value"] for snapshot in baseline_eligible)
    theme_value_multiple = (round(baseline_value / theme_baseline, 2)
                            if theme_baseline else None)

    ranked = sorted(snapshots, key=lambda item: (-(item["trading_value"] or 0),
                                                 -(item["change_rate"] or 0), item["name"]))
    leaders = ranked[:LEADER_COUNT]
    leader_value_multiple = max((leader["value_multiple"] for leader in leaders
                                 if leader["value_multiple"] is not None), default=None)

    # 상위 3종목 수급(기관+외국인)만 조회한다.
    for leader in leaders:
        rows = None
        if supply_provider is not None:
            try:
                rows = supply_provider(leader["code"])
            except Exception as exc:
                print("SECTOR RADAR SUPPLY ERROR:", leader["code"], type(exc).__name__)
                rows = None
        supply_row = supply_for_date(rows, signal)
        if supply_row is not None:
            leader["supply"] = {
                "foreign_net": supply_row["foreign_net"],
                "institution_net": supply_row["institution_net"],
                "individual_net": supply_row.get("individual_net"),
                "foreign_hold_ratio": supply_row.get("foreign_hold_ratio"),
            }
    available_leaders = [leader for leader in leaders if leader.get("supply")]
    supply_available = bool(leaders) and len(available_leaders) == len(leaders)
    if supply_available:
        supply_status = "ok"
        supply_net_sum = sum(leader["supply"]["foreign_net"] + leader["supply"]["institution_net"]
                             for leader in leaders)
        supply_condition = supply_net_sum > 0
    else:
        supply_status = "partial" if available_leaders else "unavailable"
        supply_net_sum = (sum(leader["supply"]["foreign_net"] + leader["supply"]["institution_net"]
                              for leader in available_leaders) if available_leaders else None)
        supply_condition = None  # 조건 보류 — 수급 미확인으로 표시
    unverified_supply = not supply_available

    catalysts = match_catalyst_news(news, theme, now, catalyst_window_hours)
    catalyst_count = len(catalysts)
    catalyst_condition = (catalyst_count >= CATALYST_MIN_COUNT) if require_catalyst else None

    chase_reasons = []
    for leader in leaders:
        if leader["is_limit_up"]:
            chase_reasons.append(f"{leader['name']} 상한가(+{leader['change_rate']:.2f}%)")
        if leader["run_5d"] is not None and leader["run_5d"] >= RUN5_CHASE_THRESHOLD:
            chase_reasons.append(f"{leader['name']} 5일 누적 +{leader['run_5d']:.1f}%")
        if leader["from_low_60d"] is not None and leader["from_low_60d"] >= FROM_LOW60_CHASE_THRESHOLD:
            chase_reasons.append(f"{leader['name']} 60일 저점 대비 +{leader['from_low_60d']:.0f}%")
    leader_names = [leader["name"] for leader in leaders]
    warning_titles = _investment_warning_titles(news, theme, now, catalyst_window_hours,
                                                leader_names)[:2]
    for title in warning_titles:
        chase_reasons.append(f"투자경고 키워드: {title}")

    # 대장주별 추격 등급(개편안 C) — 관측·표시용, 점수·순위와 무관(score_effect=0).
    theme_wide_warning = bool(warning_titles) and not any(
        name in title for title in warning_titles for name in leader_names)
    for leader in leaders:
        leader_warning = theme_wide_warning or any(leader["name"] in title for title in warning_titles)
        classified = classify_chase_stage(
            change_rate=leader["change_rate"], run_5d=leader["run_5d"],
            from_low_60d=leader["from_low_60d"], value_multiple=leader["value_multiple"],
            supply=leader.get("supply"), warning=leader_warning)
        leader["chase_stage"] = classified["stage"]
        leader["chase_label"] = classified["label"]
        leader["chase_reasons"] = classified["reasons"]
    chase_summary = summarize_chase_stages(leaders)

    conditions = {
        "breadth": breadth_ratio is not None and breadth_ratio >= BREADTH_RATIO_MIN,
        "average": average_change is not None and average_change >= AVERAGE_CHANGE_MIN,
        "value_multiple": (
            (theme_value_multiple is not None and theme_value_multiple >= VALUE_MULTIPLE_MIN)
            or (leader_value_multiple is not None
                and leader_value_multiple >= LEADER_VALUE_MULTIPLE_MIN)
        ),
        "gain10": len(up10) >= GAIN10_COUNT_MIN,
        "supply": supply_condition,
        "catalyst": catalyst_condition,
    }
    triggered = all(value is not False for value in conditions.values())

    notes = []
    if unverified_supply:
        notes.append(f"수급 확인 불가({supply_status}) — 수급 조건 보류")
    if catalyst_count < CATALYST_MIN_COUNT:
        notes.append(f"촉매 {catalyst_count}건 — 기준 {CATALYST_MIN_COUNT}건 미달")
    if missing:
        notes.append(f"데이터 미확인 {len(missing)}종목")

    return {
        "theme_key": theme_key,
        "theme_name": theme["name"],
        "score_effect": 0,
        "status": "ok",
        "as_of": signal,
        "universe_count": universe_count,
        "evaluated_count": evaluated_count,
        "missing": missing,
        "breadth": {
            "up5_count": len(up5),
            "up5_ratio": breadth_ratio,
            "up10_count": len(up10),
            "up_count": len(up),
        },
        "average_change": average_change,
        "theme_trading_value": theme_trading_value,
        "theme_baseline_trading_value": theme_baseline,
        "theme_value_multiple": theme_value_multiple,
        "leader_value_multiple": leader_value_multiple,
        "leaders": leaders,
        "supply": {"status": supply_status, "available": supply_available,
                   "net_sum": supply_net_sum},
        "supply_available": supply_available,
        "unverified_supply": unverified_supply,
        "catalysts": catalysts,
        "catalyst_count": catalyst_count,
        "catalyst_unconfirmed": catalyst_count < CATALYST_MIN_COUNT,
        "chase_warning": bool(chase_reasons),
        "chase_reasons": chase_reasons,
        "chase_summary": chase_summary,
        "conditions": conditions,
        "triggered": triggered,
        "notes": notes,
    }


# ---------------------------------------------------------------- 수집 오케스트레이션
def build_sector_radar(*, now=None, news=None, price_cache=None,
                       history_fetcher=None, supply_fetcher=None,
                       require_catalyst=True, theme_keys=None):
    """모든 테마의 레이더를 만든다. 종목·테마 단위 예외는 격리한다(봇을 멈추지 않는다)."""
    now = _as_seoul_time(now)
    keys = list(theme_keys) if theme_keys else list(THEME_UNIVERSES.keys())
    getter = history_fetcher or (lambda code: fetch_daily_history(code, now=now, cache=price_cache))
    supplier = supply_fetcher or fetch_supply_trend
    supply_cache = {}

    def supply_provider(code):
        if code not in supply_cache:
            try:
                supply_cache[code] = supplier(code) or []
            except Exception as exc:
                print("SECTOR RADAR SUPPLY ERROR:", code, type(exc).__name__)
                supply_cache[code] = []
        return supply_cache[code]

    histories = {}
    for key in keys:
        if key not in THEME_UNIVERSES:
            print("SECTOR RADAR UNKNOWN THEME:", key)
            continue
        for stock in THEME_UNIVERSES[key]["stocks"]:
            code = stock["code"]
            if code in histories:
                continue
            try:
                histories[code] = getter(code) or []
            except Exception as exc:
                print("SECTOR RADAR HISTORY ERROR:", code, type(exc).__name__)
                histories[code] = []

    radars = []
    for key in keys:
        if key not in THEME_UNIVERSES:
            continue
        theme = THEME_UNIVERSES[key]
        theme_histories = {stock["code"]: histories.get(stock["code"], [])
                           for stock in theme["stocks"]}
        try:
            radar = evaluate_theme_radar(key, theme_histories, supply_provider=supply_provider,
                                         news=news, now=now, require_catalyst=require_catalyst)
        except Exception as exc:
            print("SECTOR RADAR ERROR:", key, type(exc).__name__)
            continue
        radars.append(radar)
        _log_radar_summary(radar)
    return radars


def _log_radar_summary(radar):
    """발화 여부와 조건 판정을 로그 한 줄로 남긴다(카드 생략 시 디버그 근거)."""
    print("SECTOR RADAR:", radar.get("theme_key"), radar.get("as_of"),
          "status=" + str(radar.get("status")),
          "triggered=" + str(radar.get("triggered")),
          "evaluated=" + str(radar.get("evaluated_count")) + "/" + str(radar.get("universe_count")),
          "avg=" + str(radar.get("average_change")),
          "breadth=" + str((radar.get("breadth") or {}).get("up5_count")),
          "theme_mult=" + str(radar.get("theme_value_multiple")),
          "leader_mult=" + str(radar.get("leader_value_multiple")),
          "catalysts=" + str(radar.get("catalyst_count")),
          "conditions=" + str(radar.get("conditions")))


def build_sector_radar_summary(radars):
    """project_status에 담을 요약(테마별 결과 + 발화 카드 목록)."""
    radars = radars or []
    cards = [card for card in (format_sector_radar_card(radar) for radar in radars) if card]
    return {
        "as_of": next((radar.get("as_of") for radar in radars if radar.get("as_of")), None),
        "themes": radars,
        "triggered_themes": [radar.get("theme_name") for radar in radars
                             if radar.get("triggered")],
        "cards": cards,
    }


# ---------------------------------------------------------------- 카드 포맷
def _format_trading_value(value):
    number = _finite_number(value)
    if number is None:
        return "확인불가"
    if number >= 1_0000_0000_0000:
        jo = int(number // 1_0000_0000_0000)
        eok = int(round((number - jo * 1_0000_0000_0000) / 1_0000_0000))
        if eok >= 10000:
            jo, eok = jo + 1, 0
        return f"{jo}조 {eok:,}억" if eok else f"{jo}조"
    if number >= 1_0000_0000:
        return f"{number / 1_0000_0000:,.0f}억"
    if number >= 1_0000:
        return f"{number / 1_0000:,.0f}만원"
    return f"{number:,.0f}원"


def _format_shares(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "확인불가"
    if abs(value) >= 10000:
        return f"{value / 10000:+.2f}만주"
    return f"{int(value):+,}주"


def _format_signal_date(value):
    try:
        day = date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value or "")
    weekday = "월화수목금토일"[day.weekday()]
    return f"{day.isoformat()}({weekday})"


def format_sector_radar_card(radar):
    """발화한 레이더만 텔레그램 HTML 카드로 만든다. 발화하지 않으면 빈 문자열."""
    if not isinstance(radar, dict) or radar.get("status") != "ok" or not radar.get("triggered"):
        return ""
    theme_name = html.escape(str(radar.get("theme_name") or ""))
    lines = [f"📡 어제의 쏠림 — {theme_name} · {_format_signal_date(radar.get('as_of'))}"]

    leaders = radar.get("leaders") or []
    summary = radar.get("chase_summary")
    if not summary and any(stock.get("chase_stage") for stock in leaders):
        summary = summarize_chase_stages(leaders)
    if summary:
        counts = summary.get("counts") or {}
        lines.append(
            f"어제의 쏠림 등급: {summary.get('label')} — "
            f"🟢 초기 점화 {counts.get(CHASE_FIRST_IGNITION, 0)} · "
            f"🟡 추세 연장 {counts.get(CHASE_EXTENDED, 0)} · "
            f"🔴 과열·추격 주의 {counts.get(CHASE_EXHAUSTED, 0)}"
        )

    breadth = radar.get("breadth") or {}
    universe = radar.get("universe_count") or 0
    evaluated = radar.get("evaluated_count") or 0
    coverage = f" (평가 {evaluated}/{universe})" if evaluated != universe else ""
    average = radar.get("average_change")
    average_text = f"{average:+.2f}%" if isinstance(average, (int, float)) else "확인불가"
    multiple = radar.get("theme_value_multiple")
    multiple_text = f"20일 평균 {multiple:.1f}배" if multiple is not None else "20일 평균 확인불가"
    lines.append(
        f"브레드스 {breadth.get('up5_count', 0)}/{universe} +5%↑{coverage} · 평균 {average_text}"
        f" · 거래대금 {_format_trading_value(radar.get('theme_trading_value'))} ({multiple_text})"
    )
    lines.append(f"+10%↑ {breadth.get('up10_count', 0)}종목 · 상승 {breadth.get('up_count', 0)}종목")

    lines.append("대장주 3 (거래대금 순)")
    for index, stock in enumerate(radar.get("leaders") or [], 1):
        name = html.escape(str(stock.get("name") or stock.get("code") or "이름 미확인"))
        code = html.escape(str(stock.get("code") or ""), quote=True)
        link = f'<a href="{NAVER_STOCK_URL.format(code=code)}">{name}</a>' if code else name
        change = stock.get("change_rate")
        change_text = f"{change:+.2f}%" if isinstance(change, (int, float)) else "등락 확인불가"
        limit_text = " 상한가" if stock.get("is_limit_up") else ""
        stock_multiple = stock.get("value_multiple")
        stock_multiple_text = (f"{stock_multiple:.1f}배" if stock_multiple is not None
                               else "배수 확인불가")
        supply = stock.get("supply")
        if supply:
            supply_text = (f"기관 {_format_shares(supply.get('institution_net'))}·"
                           f"외국인 {_format_shares(supply.get('foreign_net'))}")
        else:
            supply_text = "수급 미확인"
        if stock.get("chase_stage"):
            lines.append(
                f"{index}. {link} {change_text}{limit_text} · "
                f"거래대금 {_format_trading_value(stock.get('trading_value'))}"
                f" · {supply_text}"
            )
            label = stock.get("chase_label") or chase_stage_label(stock["chase_stage"])
            volume_multiple = stock.get("volume_multiple")
            multiple_text = (f"거래대금 {stock_multiple_text} · "
                             f"거래량 {volume_multiple:.1f}배" if _is_number(volume_multiple)
                             else f"거래대금 {stock_multiple_text} · 거래량 확인불가")
            persistence_text = (stock.get("persistence_label")
                                or persistence_label(stock.get("persistence_tag")))
            lines.append(f"   {label} · {multiple_text} · {persistence_text}")
        else:
            lines.append(
                f"{index}. {link} {change_text}{limit_text} · "
                f"거래대금 {_format_trading_value(stock.get('trading_value'))} ({stock_multiple_text})"
                f" · {supply_text}"
            )

    catalysts = radar.get("catalysts") or []
    if catalysts:
        shown = []
        for article in catalysts[:3]:
            title = str(article.get("title") or "").strip()
            if len(title) > 60:
                title = title[:59] + "…"
            escaped = html.escape(title)
            href = str(article.get("link") or "").strip()
            if href:
                shown.append(f'<a href="{html.escape(href, quote=True)}">{escaped}</a>')
            else:
                shown.append(escaped)
        lines.append(f"촉매 {radar.get('catalyst_count', len(catalysts))}건: " + " / ".join(shown))
    else:
        lines.append("촉매 미확인 — 수치·수급만으로 발화")

    if radar.get("chase_warning"):
        reasons = ", ".join(str(reason) for reason in (radar.get("chase_reasons") or []))
        lines.append(f"⚠️ 추격 주의 — 첫날이 아닙니다: {reasons}")
    if radar.get("unverified_supply"):
        lines.append("※ 수급 확인 불가 — 수급 조건 보류(수치만으로 발화)")
    return "\n".join(lines)
