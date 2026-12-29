from event_understanding_engine import (
    understand_event,
    assess_event_evidence,
    classify_article_role,
)
from collections import defaultdict
import re
from event_identity_engine import event_facts, same_event, instance_key, publisher, corroboration_bonus
from financial_state_engine import assess_financial_states, contract_score_cap

# 확정 체결 문장이 없는 계약은 요약 한 구절만으로 80점이 되지 않게 상한을 둔다.
CONTRACT_UNSIGNED_CAP = 40

# 사이버 침해사고·정보 유출·보안 규제(INCIDENT)는 추천 문턱(70) 미만 60점으로 고정한다.
# 교차보도 가산(source_bonus)으로도 70을 넘지 못하게 한다.
INCIDENT_SCORE_CAP = 60

# 군사 공습·지정학(GEOPOLITICAL)과 국방 R&D·협약·수주(DEFENSE_ORDER)도
# INCIDENT와 같은 관측 전용(60점 상한, 단독 추천·속보 미발송) 유형이다.
GEOPOLITICAL_SCORE_CAP = 60
DEFENSE_ORDER_SCORE_CAP = 60
RADAR_OBSERVED_EVENT_TYPES = frozenset({"INCIDENT", "GEOPOLITICAL", "DEFENSE_ORDER"})
RADAR_OBSERVED_SCORE_CAPS = {
    "INCIDENT": INCIDENT_SCORE_CAP,
    "GEOPOLITICAL": GEOPOLITICAL_SCORE_CAP,
    "DEFENSE_ORDER": DEFENSE_ORDER_SCORE_CAP,
}

# 한국어 제목의 '업체에 … 6조 공급'은 체결 보도 관행이다. 금액과 상대가 함께
# 확인된 경우에만 체결로 인정한다(공급 과잉·대출 공급은 앞단에서 이미 차단).
KOREAN_SUPPLY_WITH_AMOUNT = re.compile(
    r"(?:에|에게)\s*.{1,40}\d[\d,.]*\s*(?:억|조|만)\s*원?.{0,10}공급"
    r"|\d[\d,.]*\s*(?:억|조|만)\s*원?\s*(?:규모)?[^.]{0,30}(?:에|에게)\s*.{1,40}공급")

IMPORTANT_KEYWORDS = [
    "investment", "invest", "capex", "spending",
    "contract", "supply", "deal", "order",
    "data center", "datacenter", "gpu", "hbm",
    "semiconductor", "memory", "micron", "nvidia",
    "tsmc", "broadcom", "microsoft", "meta",
    "amazon", "google", "oracle", "openai",
    "fed", "cpi", "ppi", "tariff", "export ban",

    "투자", "증설", "계약", "공급", "수주",
    "데이터센터", "반도체", "메모리", "장기 공급",
    "차량용", "LPDRAM", "NOR", "UFS", "SDV",
    "금리", "연준", "관세", "수출규제"
]

BLOCK_KEYWORDS = [
    # 투자 권유·목록형 기사
    "should investors care",
    "stocks to buy",
    "top stocks",
    "best stocks",
    "watchlist",
    "stock picks",

    # 비교·해설·의견 기사
    " vs. ",
    " vs ",
    "versus",
    "comparison",
    "what revenue growth",
    "what investors need to know",
    "for investors",
    "opinion",
    "column",
    "preview",
    "why shares",
    "billionaire",
    "analyst says",

    # 한국 저품질 기사
    "포럼",
    "세미나",
    "간담회",
    "출범",
    "기념식",
    "토론회",
    "칼럼",
    "루머",
    "추천주",
    "주목할 종목",
    # 미국 해설/분석 기사
    "what it means",
    "what you need to know",
    "should investors worry",
    "investors should be watching",
    "outlook",

    "analysis",

    "commentary",

    "insight",

    "review",

    "summary",

    # 한국 해설/분석 기사

    

    "평가",

    

    

    "분석",

    "의견",

    "진단",

    "해설",

    "브리핑",

    "시황",
    "three reasons",

    "stands to win",

    "week in review",

    "what's moving markets",

    "what is moving markets",

    "stock investors",

    "세가지 이유",

    "세 가지 이유",

    "주가상승 기대",

    "투자 포인트",

    "낙폭 과대주",

    "당분간 관망",

    "[종목+]",
    
    
]

STRONG_EVENT_RULES = {
    # 실제 계약·수주
    "long-term supply agreement": 50,
    "long-term contract": 50,
    "supply agreement": 40,
    "supply contract": 40,
    "wins contract": 40,

    # 실제 투자·증설
    "to invest": 40,
    "will invest": 40,
    "investment of": 35,
    "capital spending": 35,
    "capex": 35,
    "new factory": 35,
    "new plant": 35,
    "expand production": 35,

        
    # 양산

    "mass production": 40,

    "commercial production": 40,

    "volume production": 40,

    # 승인

    

    "FDA approval": 45,

    # 인수

    "acquisition": 45,

    "acquires": 45,

    "acquired": 45,

    "merger": 45,

    # 데이터센터

    

    # AI 투자

    "AI infrastructure": 40,

    "AI investment": 40,

    # 신규 고객

    "new customer": 35,

    "major customer": 35,

    # 한국어
    "장기 공급 계약": 50,
    "장기 공급계약": 50,
    "공급 계약": 40,
    "공급계약": 40,
    "대규모 수주": 40,
    "투자 확대": 35,
    "공장 투자": 35,
    "공장 증설": 35,
    "생산 확대": 35,
    "양산 시작": 35,
    "양산": 40,

    "상업 생산": 40,

    "FDA 승인": 45,

    "인수": 45,

    "합병": 45,

    "데이터센터": 35,

    "AI 인프라": 40,

    "신규 고객": 35,
}

def normalize_title(title):
    title = title.lower()

    remove_words = [
        "reuters", "bloomberg", "cnbc",
        "breaking", "exclusive", "update",
        "속보", "단독"
    ]

    for word in remove_words:
        title = title.replace(word, "")

    return title.strip()


def is_block_news(article):
    title = article.get("title", "").lower()

    for word in BLOCK_KEYWORDS:
        if word.lower() in title:
            return True, word

    return False, ""


def detect_event_type(article):
    """
    ORION V2 사건 판별기

    핵심:
    1. 기사에서 가능한 사건을 전부 찾는다.
    2. 첫 키워드에 걸렸다고 바로 종료하지 않는다.
    3. 가장 구체적이고 실제 돈의 흐름과 가까운 사건을 주 사건으로 선택한다.
    """

    title = str(article.get("title", "") or "")
    summary = str(article.get("summary", "") or "")
    source = str(article.get("source", "") or "")

    text = f"{title} {summary}".lower()

    candidates = []

    def add_event(event_type, importance, reason):
        candidates.append({
            "event_type": event_type,
            "importance": importance,
            "reason": reason
        })

    # =================================================
    # 1. 공식기관 사건
    # =================================================

    if source.startswith("FED_"):

        if any(p in text for p in [
            "fomc statement",
            "federal open market committee",
            "target range for the federal funds rate",
            "interest rate decision",
            "maintain the target range",
            "rate cut",
            "rate hike"
        ]):
            add_event(
                "FOMC",
                95,
                "FOMC·미국 통화정책 결정"
            )

        if "powell" in text and any(p in text for p in [
            "monetary policy",
            "inflation",
            "interest rate",
            "labor market",
            "employment",
            "economic outlook"
        ]):
            add_event(
                "POWELL",
                90,
                "파월 핵심 통화정책·경제 발언"
            )

        if any(p in text for p in [
            "monetary policy",
            "interest rate",
            "inflation",
            "price stability",
            "labor market",
            "employment"
        ]):
            add_event(
                "FED_SPEECH",
                70,
                "Fed 위원 통화정책·경제 발언"
            )

        if any(p in text for p in [
            "bank regulation",
            "financial regulation",
            "capital requirements",
            "bank supervision",
            "financial stability"
        ]):
            add_event(
                "FED_REGULATION",
                55,
                "Fed 금융규제·금융시스템 정책"
            )

    if source.startswith("BLS_"):
        add_event(
            "MACRO",
            90,
            "미국 공식 경제지표"
        )

    # =================================================
    # 2. 정책 / 관세 / 규제
    # =================================================

    if any(p in text for p in [
        "imposes tariff",
        "raises tariff",
        "cuts tariff",
        "export ban",
        "export restriction",
        "sanctions",
        "tariff announced",
        "관세 부과",
        "관세 인상",
        "수출 규제",
        "수출 금지",
        "제재 발표"
    ]):
        add_event(
            "POLICY",
            90,
            "정부 정책·관세·규제 변화"
        )

    # =================================================
    # 3. M&A

    # 실제 인수·합병 "행동"이 제목에 확인될 때만 인정

    # =================================================

    ma_action_patterns = [

        # 영어 - 실제 행동

        " acquires ",

        " acquired ",

        " to acquire ",

        " agrees to acquire ",

        " agreed to acquire ",

        " completes acquisition",

        " completed acquisition",

        " merger completed",

        " completes merger",

        " takeover bid",

        # 한국어 - 실제 행동

        "인수한다",

        "인수했다",

        "인수 완료",

        "인수 확정",

        "인수 계약",

        "인수키로",

        "합병한다",

        "합병했다",

        "합병 완료",

        "합병 확정",

        "품었다",

        "품고",

    ]

    title_check = f" {title.lower()} "

    if any(p in title_check for p in ma_action_patterns):

        add_event(

            "M&A",

            80,

            "실제 인수·합병 행동 발생"

        )
    # =================================================
    # 4. 계약 / 수주 / 수주잔고
    

    # 실제 계약·수주가 제목에서 확인될 때만 인정
    # =================================================

    contract_title_patterns = [
        "wins contract",
        "won contract",
        "signed contract",
        "signs contract",
        "supply agreement",
        "supply contract",
        "purchase order",
        "long-term agreement",
        "orderbook",
        "backlog",

        "공급계약 체결",
        "공급계약",
        "장기 공급계약",
        "수주",
        "수주잔고",
        "계약 체결",
    ]

    if any(p in title.lower() for p in contract_title_patterns):
        add_event(
            "CONTRACT",
            80,
            "실제 계약·수주·수주잔고 변화"
        )

    # =================================================
    # 5. 투자 / CAPEX
    # =================================================

    capex_title_patterns = [
        "will invest",
        "to invest",
        "plans to invest",
        "announced investment",
        "capital expenditure",
        "capex",
        "spending plan",
        "spending plans",
        "boosts spending",
        "raises spending",

        "투자 확대",
        "투자 계획",
        "설비투자",
        "투자 축소",
        "투자한다",
        "투자하기로",
        "투자 결정",
    ]

    if any(p in title.lower() for p in capex_title_patterns):
        add_event(
            "CAPEX",
            80,
            "실제 투자·CAPEX 변화"
        )

    # =================================================
    # 6. 생산 / 증설 / 양산
    # =================================================

    if any(p in text for p in [
        "new factory",
        "new plant",
        "expand production",
        "expands production",
        "mass production",
        "commercial production",
        "begins production",
        "공장 증설",
        "생산 확대",
        "양산 시작",
        "양산 본격화"
    ]):
        add_event(
            "PRODUCTION",
            75,
            "생산능력·증설·양산 변화"
        )

    # =================================================
    # 7. 실적 / 가이던스
    #    다른 구체적 사건보다 뒤에서 판정
    # =================================================

    earnings_signals = [
        "reports revenue",
        "reported revenue",
        "record revenue",
        "revenue rose",
        "revenue grew",
        "revenue growth",
        "reports earnings",
        "reported earnings",
        "earnings beat",
        "earnings miss",
        "profit surge",
        "profit rose",
        "profit growth",
        "raises guidance",
        "raised guidance",
        "raised guide",
        "guided to",
        "guides to",
        "guidance of",
        "forecasts revenue",
        "forecast revenue",
        "expects revenue",
        "expected revenue",
        "revenue forecast",
        "cuts guidance",
        "lowered guidance",
        "quarterly results",
        "실적 발표",
        "영업이익",
        "매출액",
        "매출 증가",
        "영업이익 증가"
    ]

    if any(p in text for p in earnings_signals):
        add_event(
            "EARNINGS",
            70,
            "기업 실적·가이던스 변화"
        )

    # =================================================
    # 8. 후보가 없으면 사건 아님
    # =================================================

    if not candidates:
        return {
            "is_event": False,
            "event_type": "NO_EVENT",
            "importance": 0,
            "reason": "실제 행동·변화 확인 안 됨"
        }

    # =================================================
    # 9. 가장 중요한 사건 선택
    # =================================================

    priority = {
        "FOMC": 100,
        "POLICY": 95,
        "POWELL": 90,
        "M&A": 85,
        "CONTRACT": 84,
        "CAPEX": 83,
        "PRODUCTION": 82,
        "MACRO": 80,
        "EARNINGS": 70,
        "FED_SPEECH": 60,
        "FED_REGULATION": 50
    }

    best = max(
        candidates,
        key=lambda x: (
            priority.get(x["event_type"], 0),
            x["importance"]
        )
    )

    return {
        "is_event": True,
        "event_type": best["event_type"],
        "importance": best["importance"],
        "reason": best["reason"],
        "detected_events": [
            x["event_type"]
            for x in candidates
        ]
    }
    
def classify_event_status(article):
    """
    사건의 '신분'을 분류한다.

    PRIMARY   : 공식기관/기업이 직접 발표한 1차 정보
    CONFIRMED : 실제 발생한 사건을 보도한 기사
    ANALYSIS  : 전망/해설/분석/투자아이디어
    RUMOR     : 루머/가능성/협상설 등 미확정 정보
    """

    title = str(article.get("title", "") or "")
    summary = str(article.get("summary", "") or "")
    source = str(article.get("source", "") or "")

    text = f"{title} {summary}".lower()

    # ---------------------------------------------
    # 1. RUMOR - 가장 먼저 검사
    # ---------------------------------------------
    rumor_patterns = [
        "rumor",
        "rumors",
        "reportedly",
        "may acquire",
        "might acquire",
        "could acquire",
        "possible merger",
        "considering acquisition",
        "in talks",
        "early talks",
        "exploring a deal",
        "인수설",
        "합병설",
        "매각설",
        "검토 중",
        "협상 중",
        "가능성"
        "곧 발표",

        "발표 예정",

        "발표할 예정",

        "expected to announce",

        "set to announce",
    ]

    if any(p in text for p in rumor_patterns):
        return "RUMOR"

    # ---------------------------------------------
    # 2. 공식 1차 출처
    # ---------------------------------------------
    if source.startswith("FED_"):
        return "PRIMARY"

    if source.startswith("BLS_"):
        return "PRIMARY"

    # 향후 White House / SEC / 기업 IR 추가 시
    # 이곳에서 PRIMARY로 분류한다.

    # ---------------------------------------------
    # 3. 해설 / 전망 / 투자아이디어
    # ---------------------------------------------
    analysis_patterns = [
        "outlook",
        "analysis",
        "commentary",
        "opinion",
        "preview",
        "what it means",
        "what investors",
        "should investors",
        "worth buying",
        "stocks to buy",
        "stock pick",
        "price target",
        "could rise",
        "could soar",
        "stocks to watch",

        "stock to watch",

        "shares rise",

        "shares jump",

        "stock rises",

        "stock jumps",

        "benefit from",

        "beneficiary",
        "전망",
        "분석",
        "해설",
        "칼럼",
        "주간",
        "위클리",
        "투자 포인트",
        "주목할 종목",
        "최선호주",
        "추천주",
        "목표주가",
        "투자의견",
        "전체 상장사",
        "상장사 전체",
        "코스피 상장사",
        "코스닥 상장사",
        "상장사 상반기",
        "상장사 1분기",
        "상장사 2분기",
        "상장사 3분기",
        "상장사 4분기",
        "수주 기대",
        "수주길 연다",
        "주목",

        "수혜",

        "기대감",

        "추천",

        "추천 후",

        "주가 상승",

        "주가 상승세",

        "주식 초고수",

        "mk시그널",
        "why investors",
        "실적 발표 예정",

        "실적 발표 앞두고",

        "실적 발표를 앞두고",

        "earnings due",
        "설비투자 대비",

        "투자 여력",

        "투자 재원",
        "장세 복귀",
        "복귀 대기",
    ]
    title_lower = title.lower().strip()

    if title_lower.startswith((

        "will ",

        "should ",

        "can ",

        "why ",

        "how "

    )):

        return "ANALYSIS"
    if any(p in text for p in analysis_patterns):
        return "ANALYSIS"

    # ---------------------------------------------
    # 4. 나머지 실제 사건 기사
    # ---------------------------------------------
    return "CONFIRMED"


def calc_event_score(article):

    result = understand_event(article)

    # 실제 사건이 아니면 즉시 제거
    if not result["is_real_event"]:
        return 0, [
            result["reason"]
        ]

    event_type = result["event_type"]

    # 사건 종류별 기본 점수
    importance = {
        "FOMC": 95,
        "POLICY": 90,
        "POWELL": 90,
        "M&A": 85,
        "CONTRACT": 80,
        "CAPEX": 80,
        "PRODUCTION": 75,
        "MACRO": 90,
        "EARNINGS": 70,
        "FED_SPEECH": 70,
        "FED_REGULATION": 55,
        # 추천 문턱(70) 미만 촉매 — 단독 추천·속보 금지
        "INCIDENT": 60,
        "GEOPOLITICAL": 60,
        "DEFENSE_ORDER": 60,
    }

    score = importance.get(event_type, 70)

    reasons = [
        "사건신분:CONFIRMED",
        f"사건유형:{event_type}",
        result["reason"],
    ]

    market = article.get("market", "")
    source = article.get("source", "")

    if market == "US":
        reasons.append("US")

    # 공식기관 원문
    if source.startswith("FED_") or source.startswith("BLS_"):
        reasons[0] = "사건신분:PRIMARY"
        score = min(100, score + 5)
        reasons.append("공식출처")

    cap = contract_score_cap(article, event_type)
    if cap is not None:
        score = min(score, cap)
        reasons[0] = '사건신분:PRELIMINARY'
        reasons.append('예비·비구속 계약: 확정계약 점수 상한 적용')

    # 계약: 기사 안에 확정 체결(signed) 문장이 있어야만 높은 점수를 유지한다.
    # 미확정·계획·예비 단계뿐이면 계약 점수 상한으로 내린다.
    if event_type == 'CONTRACT':
        claims = assess_financial_states(article).get('contract_claims') or []
        signed = any(claim.get('state') == 'signed' for claim in claims)
        if not signed and KOREAN_SUPPLY_WITH_AMOUNT.search(str(article.get('title', '') or '')):
            signed = True
            reasons.append('제목에 금액·상대가 함께 있는 공급 계약')
        if not signed:
            if score > CONTRACT_UNSIGNED_CAP:
                reasons[0] = '사건신분:PRELIMINARY'
                reasons.append('확정 체결 문장 없음: 계약 점수 상한 %d' % CONTRACT_UNSIGNED_CAP)
            score = min(score, CONTRACT_UNSIGNED_CAP)
    if event_type in RADAR_OBSERVED_EVENT_TYPES:
        # 해킹·유출·보안 규제, 군사 공습, 국방 R&D 협약 뉴스만으로는 추천 문턱(70)을 넘지 못한다.
        cap = RADAR_OBSERVED_SCORE_CAPS[event_type]
        score = min(score, cap)
        reasons.append('%s 상한 %d: 단독 추천·속보 미발송' % (event_type, cap))
    return min(score, 100), reasons


def make_event_grade(score):
    if score >= 90:
        return "S"
    elif score >= 70:
        return "A"
    elif score >= 50:
        return "B"
    elif score >= 30:
        return "C"
    else:
        return "D"



def make_event_key(article):

    title = str(
        article.get("title", "") or ""
    )

    normalized = normalize_title(title)

    # -------------------------------------------------
    # 사건 종류
    # -------------------------------------------------

    event = understand_event(article)

    event_type = event.get(
        "event_type",
        "UNKNOWN"
    )


    # =================================================
    # 1. 한국어 기사
    #
    # 제목 첫 단어가 아니라
    # "사건 행동 바로 앞의 기업명"을 우선 찾는다.
    #
    # 예:
    # 엔비디아 수요 대응…심텍, 증설 결정
    #                  ↑
    #                심텍
    # =================================================

    if re.search(r"[가-힣]", title):

        korean_event_words = [
            "증설",
            "공급계약",
            "공급 계약",
            "수주",
            "계약 체결",
            "본계약",
            "투자",
            "공장 건설",
            "생산능력 확대",
            "인수",
            "합병",
            "실적 발표",
            "매출",
            "영업이익",
            "순이익",
        ]

        # 쉼표 앞에 명시된 기업명을 우선한다.
        explicit = re.match(r"^\s*([가-힣A-Za-z0-9&.]{2,})\s*[,，]", title)
        if explicit:
            return f"{explicit.group(1)}_{event_type}"

        # 공급받는 시설/장소를 공급 기업으로 추측하지 않는다.
        if re.search(r"(?:원전|공장|시설|데이터센터)(?:에|에서)\s", title):
            import hashlib
            digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]
            return f"UNKNOWN_{digest}_{event_type}"

        # 사건 단어가 등장하는 위치 찾기
        event_positions = []

        for word in korean_event_words:

            pos = title.find(word)

            if pos != -1:
                event_positions.append(pos)

        if event_positions:

            event_pos = min(event_positions)

            # 사건 단어 앞부분만 사용
            before_event = title[:event_pos]

            # 따옴표 안의 설명 문구 제거
            before_event = re.sub(
                r'["“][^"”]*["”]',
                " ",
                before_event
            )

            # 괄호/특수문자 → 공백
            before_event = re.sub(
                r"[^가-힣A-Za-z0-9]+",
                " ",
                before_event
            )

            before_event = re.sub(
                r"\s+",
                " ",
                before_event
            ).strip()

            words = before_event.split()

            # 사건 직전 마지막 단어를 주체 후보로 사용
            if words:

                company = words[-1]

                # 너무 일반적인 단어 제외
                bad_company_words = {
                    "매출",
                    "영업이익",
                    "순이익",
                    "정부",
                    "시장",
                    "코스피",
                    "코스닥",
                    "증시",
                    "주가",
                    "실적",
                    "분기",
                    "상반기",
                    "하반기",
                }

                if company not in bad_company_words:

                    return (
                        f"{company}_"
                        f"{event_type}"
                    )


        # -------------------------------------------------
        # 사건 위치 방식으로 회사명을 못 찾았을 경우
        # 쉼표 앞 기업명을 사용
        #
        # 예:
        # SK, ...
        # 삼성전자, ...
        # -------------------------------------------------

        comma_match = re.search(
            r"([가-힣A-Za-z0-9&]+)\s*,",
            title
        )

        if comma_match:

            company = comma_match.group(1)

            return (
                f"{company}_"
                f"{event_type}"
            )


    # =================================================
    # 2. 영문 기사
    # =================================================

    clean_title_for_company = re.sub(
        r"[^A-Za-z0-9 ]",
        " ",
        title
    )

    clean_title_for_company = re.sub(
        r"\s+",
        " ",
        clean_title_for_company
    ).strip()

    title_company_check = (
        clean_title_for_company.lower()
    )


    # -------------------------------------------------
    # 주요 회사 alias
    #
    # 중요한 변화:
    # startswith()가 아니라 제목 전체에서 찾는다.
    # -------------------------------------------------

    company_aliases = {

        "advanced micro devices": "amd",
        "amd": "amd",

        "taiwan semiconductor": "tsmc",
        "tsmc": "tsmc",

        "nvidia": "nvidia",
        "nvda": "nvidia",

        "micron": "micron",
        "mu": "micron",

        "amazon com": "amazon",
        "amazon": "amazon",

        "microsoft": "microsoft",
        "meta": "meta",
        "google": "google",
        "alphabet": "alphabet",
        "apple": "apple",
        "tesla": "tesla",
        "broadcom": "broadcom",
    }


    company = None


    # -------------------------------------------------
    # 제목 전체에서 회사명 탐색
    #
    # 단어 경계를 사용해서
    # mu 같은 짧은 ticker 오탐 방지
    # -------------------------------------------------

    for alias, canonical in sorted(
        company_aliases.items(),
        key=lambda x: len(x[0]),
        reverse=True
    ):

        pattern = (
            r"\b"
            + re.escape(alias)
            + r"\b"
        )

        if re.search(
            pattern,
            title_company_check
        ):

            company = canonical
            break


    if company:

        return (
            f"{company}_"
            f"{event_type}"
        )


    # =================================================
    # 3. DB에 없는 영문 기업
    #
    # 제목 앞 회사명 + 행동 단어 구조 사용
    # =================================================

    company_words = (
        clean_title_for_company.split()
    )

    event_action_words = {
        "reports",
        "reported",
        "raises",
        "raised",
        "guides",
        "guided",
        "forecasts",
        "forecast",
        "expects",
        "cuts",
        "cut",
        "acquires",
        "acquired",
        "agrees",
        "wins",
        "won",
        "targets",
        "invests",
        "announces",
    }


    if company_words:

        if (
            len(company_words) >= 2
            and
            company_words[1].lower()
            in event_action_words
        ):

            company = (
                company_words[0].lower()
            )

        elif (
            len(company_words) >= 3
            and
            company_words[2].lower()
            in event_action_words
        ):

            company = (
                company_words[0]
                + "_"
                + company_words[1]
            ).lower()

        else:

            company = "_".join(
                company_words[:2]
            ).lower()


        return (
            f"{company}_"
            f"{event_type}"
        )


    # =================================================
    # 4. 마지막 fallback
    # =================================================

    clean_title = re.sub(
        r"[^가-힣A-Za-z0-9 ]",
        " ",
        normalized
    )

    clean_title = re.sub(
        r"\s+",
        " ",
        clean_title
    ).strip()

    words = clean_title.split()

    title_key = "_".join(
        words[:2]
    )

    return (
        f"{title_key}_"
        f"{event_type}"
    )
def merge_same_events(news, decisions=None):
    grouped = defaultdict(list)

    for article in news:
        score, reasons = calc_event_score(article)

        # 실제 그룹화에 사용한 판정을 기록한다. 진단용 재채점은 하지 않는다.
        if decisions is not None:
            decisions.append({
                'market': article.get('market', ''),
                'source': article.get('source', ''),
                'title': article.get('title', ''),
                'role': classify_article_role(article.get('title', ''), article.get('summary', '')),
                'score': score,
                'financial_states': assess_financial_states(article),
                'accepted': score >= 30,
                'reason': reasons[-1] if score < 30 else '사건 점수 기준 통과',
            })

        if score < 30:
            continue

        article["event_score_raw"] = score
        article["event_reasons"] = reasons

        key = make_event_key(article)
        groups = grouped[key]
        for group in groups:
            if all(same_event(article, old) for old in group):
                group.append(article)
                break
        else:
            groups.append([article])

    events = []

    for key, articles in ((key, group) for key, groups in grouped.items() for group in groups):
        best = max(
            articles,
            key=lambda x: x.get("event_score_raw", 0)
        )

        source_count = len(
            set(
                publisher(a)[0]
                for a in articles
            )
        )
        event_info = understand_event(best)
        evidence = assess_event_evidence(
            best,
            event_info
            )
        score = best.get("event_score_raw", 0)

        source_bonus = corroboration_bonus(articles)
        score += source_bonus

        # INCIDENT·GEOPOLITICAL·DEFENSE_ORDER는 교차보도 가산으로도 추천 문턱(70) 미만
        # 60점 고정을 넘지 못한다.
        if event_info.get('event_type') in RADAR_OBSERVED_EVENT_TYPES:
            score = min(score, RADAR_OBSERVED_SCORE_CAPS[event_info.get('event_type')])

        # 교차보도 가산으로 예비계약 점수 상한을 우회하지 못하게 한다.
        cap = contract_score_cap(best, event_info.get('event_type'))
        if cap is not None:
            score = min(score, cap)
            evidence = {'evidence_strength': 'MEDIUM',
                        'evidence_reason': '예비·비구속 계약이며 확정계약으로 미승격'}

        states = assess_financial_states(best)
        # 확정 체결 문장이 없는 계약은 교차보도 가산으로도 상한을 넘지 못한다.
        if event_info.get('event_type') == 'CONTRACT':
            signed = any(claim.get('state') == 'signed'
                         for claim in states.get('contract_claims', []))
            if not signed and KOREAN_SUPPLY_WITH_AMOUNT.search(str(best.get('title', '') or '')):
                signed = True
            if not signed:
                score = min(score, CONTRACT_UNSIGNED_CAP)

        if score > 100:
            score = 100

        events.append({
            "event_title": best.get("title", ""),
            "event_key": instance_key(key, articles),
            "event_subject_key": key,
            "event_facts": event_facts(best),
            "financial_states": states,
            "event_type": event_info.get("event_type", "NO_EVENT"),
            "evidence_strength": evidence.get(
                "evidence_strength",
                "WEAK"
            ),
            "evidence_reason": evidence.get(
                "evidence_reason",
                ""
            ),
            "event_score": score,
            "event_grade": make_event_grade(score),
            "articles": articles,
            "source_count": source_count,
            "source_bonus": source_bonus,
            "market": best.get("market", ""),
            "reason": best.get("event_reasons", [])
        })

    events = sorted(
        events,
        key=lambda x: x["event_score"],
        reverse=True
    )

    return events


def extract_money_flow(event):
    # 이 값은 제목의 분야 힌트이며 실제 지출/수혜 증명은 아니다.
    title = str(event.get("event_title", "") or "").lower()
    flows = []

    mapping = {
        "ai": ["AI"],
        "data center": ["데이터센터", "전력", "냉각"],
        "datacenter": ["데이터센터", "전력", "냉각"],
        "gpu": ["GPU", "HBM", "반도체"],
        "hbm": ["HBM", "반도체"],
        "memory": ["메모리", "반도체"],
        "micron": ["메모리", "반도체", "차량용 반도체"],
        "gm": ["차량용 반도체", "SDV"],
        "lpdram": ["차량용 메모리"],
        "nor": ["차량용 메모리"],
        "ufs": ["차량용 메모리"],
        "power": ["전력", "변압기"],
        "fed": ["금리", "환율", "은행"],
        "federal reserve": ["금리", "환율", "은행"],
        "cpi": ["금리", "환율"],
        "ppi": ["금리", "환율"],
        "tariff": ["관세", "수출입"],
        "투자": ["투자", "CAPEX"],
        "증설": ["증설", "장비"],
        "계약": ["계약", "공급망"],
        "공급": ["공급망"],
        "차량용": ["차량용 반도체", "SDV"],
        "데이터센터": ["데이터센터", "전력", "냉각"],
        "반도체": ["반도체"],
        "메모리": ["메모리", "반도체"],
    }

    for key, values in mapping.items():
        if re.search(r'[a-z]', key):
            # gains→AI, segment→GM, shipping→PPI, normal→NOR 등 차단.
            # AI-powered/AI반도체는 허용하되 OpenAI 같은 기업명 안의 AI는 빌리지 않는다.
            pattern = re.escape(key).replace(r'\ ', r'[\s-]+')
            if key == 'hbm':
                pattern = r'hbm(?:[234]e?)?'
            elif key in {'gpu', 'tariff', 'datacenter', 'data center'}:
                pattern += 's?'
            matched = re.search(r'(?<![a-z0-9])' + pattern + r'(?![a-z0-9])', title)
        else:
            matched = key in title
        if matched:
            for v in values:
                if v not in flows:
                    flows.append(v)

    return flows


def build_events(news, decisions=None):
    events = merge_same_events(news, decisions=decisions)

    for event in events:
        event["money_flow"] = extract_money_flow(event)

    return events
