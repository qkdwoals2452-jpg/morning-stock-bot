import re
from collections import Counter

from industry_map import INDUSTRY_MAP


STOPWORDS = {
    "증시", "주가", "상승", "하락", "급등", "급락", "오늘", "국내", "미국",
    "한국", "시장", "투자", "기업", "관련", "기대", "우려", "전망", "기록",
    "속보", "단독", "종합", "마감", "개장", "특징주",

    "계약", "공급", "공급계약", "수주", "인수", "합병",
    "양산", "생산", "공장", "증설",
    "매출", "실적", "영업이익", "분기",
    "지분",

    "news", "stock", "stocks", "market", "shares", "company", "earnings",
    "the", "and", "for", "with", "from", "after", "before", "into", "over",
    "this", "that", "are", "was", "will", "has", "have", "says", "new",

    # 아래에서는 소문자로 비교하므로 소문자로 저장
    "q1", "q2", "q3", "q4",
}


BIG_PLAYERS = {
    "meta": "데이터센터",
    "microsoft": "데이터센터",
    "amazon": "클라우드",
    "google": "AI",
    "alphabet": "AI",
    "nvidia": "반도체",
    "amd": "반도체",
    "tesla": "자율주행",
    "spacex": "우주항공",
    "starlink": "위성통신",
    "openai": "AI",
}


CONCEPT_EXPANSION = {
    "ai": [
        "AI", "데이터센터", "전력", "반도체",
        "HBM", "냉각", "서버",
    ],

    "artificial intelligence": [
        "AI", "데이터센터", "전력",
        "반도체", "HBM", "냉각",
    ],

    "data center": [
        "데이터센터", "전력", "전력기기", "변압기",
        "전선", "냉각", "냉각시스템", "ESS",
        "발전", "원전", "SMR", "배전", "송전",
    ],

    "power demand": [
        "전력", "전력기기", "변압기", "전선", "원전", "ESS",
    ],

    "electricity demand": [
        "전력", "전력기기", "변압기", "전선", "원전", "ESS",
    ],

    "grid": [
        "전력망", "전력기기", "변압기", "송전", "배전",
    ],

    "transformer": [
        "변압기", "전력기기", "전력망",
    ],

    "nuclear": [
        "원전", "SMR", "전력", "발전",
    ],

    "smr": [
        "SMR", "원전", "발전",
    ],

    "gpu": [
        "GPU", "HBM", "반도체", "패키징", "기판",
    ],

    "hbm": [
        "HBM", "반도체", "패키징", "검사장비",
    ],

    "semiconductor": [
        "반도체", "HBM", "장비", "소재", "기판",
    ],

    "robot": [
        "로봇", "감속기", "센서", "자동화",
    ],

    "robotics": [
        "로봇", "감속기", "센서", "자동화",
    ],

    "defense": [
        "방산", "미사일", "레이더", "항공우주",
    ],

    "battery": [
        "2차전지", "양극재", "음극재", "전해액", "동박",
    ],

    "copper": [
        "구리", "전선", "동박", "전력",
    ],

    "rare earth": [
        "희토류", "자석", "전기차", "방산",
    ],

    "autonomous": [
        "자율주행", "전장", "센서", "ADAS",
    ],

    "self driving": [
        "자율주행", "전장", "센서", "ADAS",
    ],

    "robotaxi": [
        "자율주행", "전장", "센서", "ADAS", "로보택시",
    ],

    "cybercab": [
        "자율주행", "전장", "센서", "ADAS", "로보택시",
    ],

    "tesla": [
        "자율주행", "전장", "센서", "ADAS", "로보택시",
    ],

    "spacex": [
        "우주항공", "위성", "위성통신", "발사체",
    ],

    "starlink": [
        "우주항공", "위성통신", "통신장비",
    ],

    "satellite": [
        "우주항공", "위성", "위성통신",
    ],

    "rocket": [
        "우주항공", "발사체",
    ],
}


# ---------------------------------------------------------------- 사이버보안 공용 사전
# 테마 기사 매칭(theme_engine) · 섹터 레이더 촉매(sector_radar_engine) ·
# 사업 검증(company_verify_engine) · INCIDENT 사건 판별(event_understanding_engine)이
# 같은 단어를 공유한다. 단독 추천 문턱(70)과 무관한 촉매·관측 라인에서만 쓴다.
CYBER_SECURITY_EN_KEYWORDS = (
    "hacked", "hacking", "cyberattack", "cyber attack", "data breach",
    "ransomware", "malware", "zero-day", "zero day",
)

# 섹터 레이더 촉매 뉴스 키워드(제목 + 요약 스니펫에서 찾는다).
# '유출'·'보안'은 넓게 쓰는 촉매 전용 단어다(INCIDENT 판별에는 넣지 않는다).
CYBER_SECURITY_CATALYST_KEYWORDS = (
    "해킹", "침해사고", "유출", "보안", "랜섬웨어", "사이버", "양자암호",
    "양자내성암호", "PQC", "전자금융감독규정", "정보보호", "제로트러스트",
    "취약점", "디도스", "DDoS", "피싱", "악성코드",
) + CYBER_SECURITY_EN_KEYWORDS

# 테마 기사 매칭(제목)용: 광범위 단어 '유출'·'보안' 대신 사건·수요를 직접 가리키는
# 단어만 쓰고, 보안 인증·제품 용어를 더한다.
CYBER_SECURITY_THEME_KEYWORDS = tuple(
    word for word in CYBER_SECURITY_CATALYST_KEYWORDS if word not in ("유출", "보안")
) + ("보안주", "EDR", "NAC", "방화벽", "VPN",
     "개인정보 유출", "개인신용정보 유출", "고객정보 유출", "정보 유출")

# 사업내용 검증(THEME_VERIFY_WORDS)용 단어.
CYBER_SECURITY_VERIFY_WORDS = (
    "보안", "정보보호", "사이버보안", "인증", "암호", "관제", "방화벽", "보안솔루션",
)

# 시황 기사('특징주','급등','강세')·정치 테마('안철수','대선','탄핵')는 촉매도 사건도 아니다.
CYBER_SECURITY_EXCLUDE_TITLE_TERMS = (
    "특징주", "급등", "급락", "상한가", "강세", "약세", "수혜주", "관련주",
    "들썩", "주가", "안철수", "윤석열", "이재명", "대선", "탄핵", "파면", "선거",
)

# INCIDENT(60점, 추천 문턱 70 미만) 사건 판별 키워드.
# 제목·요약의 공백을 제거한 본문에서 찾는다("침해 사고"="침해사고").
# '보안'·'유출'·'취약점' 단독 단어는 여기 넣지 않는다(문맥 패턴으로만 인정).
CYBER_SECURITY_INCIDENT_KEYWORDS = (
    "해킹", "침해사고", "사이버공격", "사이버위협", "해킹사고",
    "개인정보유출", "개인신용정보유출", "고객정보유출", "정보유출",
    "랜섬웨어", "악성코드", "디도스", "DDoS", "제로데이",
    "보안취약점", "양자내성암호", "양자암호", "PQC", "전자금융감독규정",
    "보안의무화", "망분리", "불법침입",
)

# ---------------------------------------------------------------- 방산·드론 공용 사전
# 섹터 레이더 촉매(defense_drone) · 지정학 공습/국방 협약 사건 판별
# (event_understanding_engine)이 같은 단어를 공유한다. 사이버보안처럼 관측·촉매 라인에서만
# 쓰고 단독 추천 문턱(70)과 무관하다.
DEFENSE_DRONE_KO_KEYWORDS = (
    "방산", "방위산업", "방위사업청", "국방", "군사", "K방산", "K-방산",
    "드론", "무인기", "무인체계", "대드론", "미사일", "공습", "정밀타격",
    "전술통신", "전술 통신", "자율전투", "자율 전투", "전투체계",
    "국방기술진흥연구소", "방산수출", "방산 수출",
)

# 'strike' 단독은 파업 등과 섞이므로 공습·타격을 가리키는 사건 표현만 넣는다.
DEFENSE_DRONE_EN_KEYWORDS = (
    "defense", "defence", "military", "airstrike", "air strike", "air-strike",
    "missile", "drone", "drones", "radar", "warship", "naval", "submarine",
    "fighter jet", "weapons", "artillery", "troops", "pentagon",
    "counter-drone", "air defense", "air defence", "autonomous combat",
    "tactical network", "defense ministry",
    "strikes on", "after strikes", "cuba strikes", "u.s. strikes", "us strikes",
    "military strike", "missile strike", "drone strike", "precision strike",
    "missile attack", "drone attack", "military attack", "armed conflict",
    "military conflict",
)

# 섹터 레이더 촉매 뉴스 키워드(제목 + 요약 스니펫에서 찾는다).
DEFENSE_DRONE_CATALYST_KEYWORDS = DEFENSE_DRONE_KO_KEYWORDS + DEFENSE_DRONE_EN_KEYWORDS

# 시황·칼럼·전망·회고·소비자 제품 기사 제목은 촉매도 사건도 아니다.
# 방산·드론과 3단계 반도체·전력·바이오 섹터 레이더가 같은 목록을 공유한다.
SECTOR_NOISE_TITLE_TERMS = (
    "특징주", "급등", "급락", "상한가", "하한가", "강세", "약세", "수혜주", "관련주",
    "들썩", "주가", "주식", "매수", "매도", "추천주", "목표주가", "리포트",
    "전망", "예상", "분석", "칼럼", "기고", "사설", "논평", "인터뷰", "토론",
    "이유", "왜 ", "무슨", "어떻게", "총정리", "한눈에", "재조명", "돌아보", "회고",
    "지난해", "작년", "과거", "사례", "역사", "월스트리트나우",
    "끝?", "될까", "오를까", "달릴까", "사야", "살까", "검토", "가능성", "업무협약",
    "양해각서",
    "stocks to buy", "stocks to watch", "should you buy", "best stocks", "top stocks",
    "stock pick", "price target", "outlook", "forecast", "prediction", "preview",
    "opinion", "column", "editorial", "explainer", "what it means", "here's why",
    "here’s why", "why ", "analysis", "recap", "revisit", "flashback", "last year",
    "years ago", "previously", "anniversary", "investors", "buy the dip",
    "rally", "surge", "soar", "plunge", "jumps", "slides", "shares", "stocks",
)
DEFENSE_DRONE_EXCLUDE_TITLE_TERMS = SECTOR_NOISE_TITLE_TERMS

# ---------------------------------------------------------------- 3단계 반도체·전력·바이오 공용 사전
# 섹터 레이더 촉매 전용. 단독 추천 문턱(70)·추천 점수와 무관한 관측 라인
# (score_effect=0)에서만 쓴다. 촉매 키워드는 제목 + 요약 스니펫에서 찾는다.
#
# 반도체(HBM·소부장): 삼성전자·SK하이닉스 같은 초대형주는 '신호탄' 촉매로만 쓰고,
# 실제 레이더 바스켓(sector_radar_engine.THEME_UNIVERSES)에서는 제외한다.
SEMICONDUCTOR_KO_KEYWORDS = (
    "반도체", "HBM", "HBM3E", "HBM4", "HBM4E", "HBM5", "고대역폭메모리",
    "D램", "DRAM", "낸드", "파운드리", "CoWoS", "첨단패키징", "패키징",
    "TC본더", "TC 본더", "하이브리드본딩", "하이브리드 본딩", "유리기판",
    "소부장", "웨이퍼", "EUV", "노광", "식각", "증착", "테스트소켓",
    "삼성전자", "SK하이닉스", "하이닉스", "마이크론", "엔비디아", "TSMC",
)

SEMICONDUCTOR_EN_KEYWORDS = (
    "semiconductor", "semiconductors", "HBM", "HBM3E", "HBM4", "HBM4E", "HBM5",
    "DRAM", "NAND", "foundry", "CoWoS", "advanced packaging", "TC bonder",
    "hybrid bonding", "glass substrate", "EUV", "wafer", "chipmaker",
    "SK Hynix", "Samsung Electronics", "Samsung", "Nvidia", "TSMC", "Micron",
    "ASML", "Applied Materials", "Lam Research", "KLA",
)

SEMICONDUCTOR_CATALYST_KEYWORDS = SEMICONDUCTOR_KO_KEYWORDS + SEMICONDUCTOR_EN_KEYWORDS

# 삼성전자·Samsung 키워드가 갤럭시·가전 기사에 걸리지 않도록 소비자 제품 제목은 뺀다.
SEMICONDUCTOR_EXCLUDE_TITLE_TERMS = SECTOR_NOISE_TITLE_TERMS + (
    "스마트폰", "갤럭시", "가전",
)

# 전력·변압기·전선·원전: AI 데이터센터 전력 수요와 송배전·원전 수주가 촉매다.
POWER_INFRA_KO_KEYWORDS = (
    "변압기", "초고압", "전력망", "전력기기", "전력 인프라", "전력인프라",
    "AI 데이터센터 전력", "데이터센터 전력", "전력 수요", "전력수요",
    "전력 계통", "전력계통", "전선", "케이블", "차단기", "개폐기",
    "배전", "송전", "송변전", "변전소", "스위치기어", "HVDC", "직류송전",
    "SMR", "소형모듈원전", "원전", "원자력", "수주", "북미", "한전", "한국전력",
    "전력구", "지중화", "ESS",
)

# 'nuclear' 단독은 핵무기 기사와 섞이므로 원전 발전을 가리키는 표현만 넣는다.
POWER_INFRA_EN_KEYWORDS = (
    "transformer", "transformers", "high-voltage", "high voltage", "power grid",
    "electric grid", "grid", "substation", "switchgear", "circuit breaker",
    "HVDC", "power cable", "power cables", "SMR", "small modular reactor",
    "nuclear power", "nuclear reactor", "nuclear plant", "nuclear energy",
    "power infrastructure", "data center power", "electricity demand", "power demand",
    "transmission line", "GE Vernova", "Siemens Energy", "Hitachi Energy",
    "Westinghouse", "Constellation Energy", "Vistra", "Oklo", "NuScale",
)

POWER_INFRA_CATALYST_KEYWORDS = POWER_INFRA_KO_KEYWORDS + POWER_INFRA_EN_KEYWORDS
POWER_INFRA_EXCLUDE_TITLE_TERMS = SECTOR_NOISE_TITLE_TERMS

# 바이오·신약·플랫폼: 기술수출(라이선스 아웃)·임상·허가·비만(GLP-1)·항암(ADC) 촉매.
BIO_KO_KEYWORDS = (
    "기술수출", "기술 수출", "라이선스아웃", "라이선스 아웃", "L/O",
    "기술이전", "기술 이전", "임상", "임상시험", "FDA", "EMA", "식약처", "허가",
    "품목허가", "신약", "신약후보", "비만", "비만치료제", "GLP-1", "GLP1",
    "항암", "ADC", "항체약물접합체", "SC제형", "SC 제형", "피하주사",
    "이중항체", "판권", "표적치료", "세포치료", "유전자치료", "mRNA", "당뇨",
)

BIO_EN_KEYWORDS = (
    "license out", "license-out", "licensing deal", "license agreement",
    "tech transfer", "technology transfer", "clinical trial", "clinical data",
    "phase 1", "phase 2", "phase 3", "FDA approval", "FDA clears", "FDA nod",
    "EMA approval", "drug approval", "obesity", "GLP-1", "GLP1", "ADC",
    "antibody-drug conjugate", "subcutaneous", "oncology", "cancer drug", "biotech",
    "breakthrough therapy", "weight loss drug", "anticancer", "antitumor",
)

BIO_CATALYST_KEYWORDS = BIO_KO_KEYWORDS + BIO_EN_KEYWORDS

# '비만'·'다이어트' 키워드가 미용·건강기능식품 기사에 걸리지 않도록 소비자 제품 제목은 뺀다.
BIO_EXCLUDE_TITLE_TERMS = SECTOR_NOISE_TITLE_TERMS + (
    "다이어트", "화장품", "미용", "성형", "건강기능식품",
)


THEME_ARTICLE_KEYWORDS = {
    "바이오": ["바이오", "치료제", "의약품", "신약", "임상", "biopharma", "therapeutic"],
    "의료기기": ["의료기기", "의료용 기기", "뉴로테크", "신경조절", "자기자극",
                 "medical device", "neurotech", "neuromodulation"],
    "AI": [
        "ai", "artificial intelligence", "인공지능",
        "nvidia", "openai", "gpu", "ai chip",
        "machine learning",
    ],

    "반도체": [
        "semiconductor", "chip", "memory", "hbm",
        "dram", "micron", "sk hynix", "삼성전자", "반도체",
    ],

    "HBM": [
        "hbm", "memory", "dram", "micron",
        "sk hynix", "삼성전자", "하이닉스",
    ],

    "GPU": [
        "gpu", "nvidia", "엔비디아", "ai chip",
    ],

    "데이터센터": [
        "data center", "datacenter", "server", "cloud",
        "데이터센터", "서버", "전력", "냉각",
    ],

    "전력": [
        "power", "electricity", "grid", "transformer",
        "전력", "변압기", "전선", "송전", "배전",
    ],

    "전력기기": [
        "power", "grid", "transformer", "전력기기", "변압기",
    ],

    "변압기": [
        "transformer", "grid", "변압기", "전력기기",
    ],

    "전선": [
        "cable", "wire", "grid", "전선", "케이블",
    ],

    "원전": [
        "nuclear", "smr", "원전", "원자력",
    ],

    "SMR": [
        "smr", "nuclear", "소형모듈원전",
    ],

    "로봇": [
        "robot", "robotics", "로봇", "휴머노이드",
    ],

    "방산": [
        "defense", "missile", "radar",
        "방산", "미사일", "레이더",
    ],

    "우주항공": [
        "spacex", "starlink", "satellite", "rocket",
        "space", "위성", "위성통신", "우주",
    ],

    "스타링크": [
        "starlink", "satellite internet",
        "위성통신", "저궤도위성",
    ],

    "위성통신": [
        "satellite", "starlink",
        "communication satellite", "위성통신",
    ],

    "우주": [
        "space", "spacex", "rocket",
        "launch", "orbit", "우주", "위성",
    ],

    "자율주행": [
        "robotaxi", "cybercab", "tesla",
        "autonomous", "self driving",
        "자율주행", "로보택시", "전장", "adas",
    ],

    "2차전지": [
        "battery", "lithium", "배터리", "2차전지",
    ],

    "사이버보안": list(CYBER_SECURITY_THEME_KEYWORDS),
}


def build_event_analysis_themes(events, frequency_themes=()):
    """고득점 사건을 명시된 분야의 검증 입력으로 연결한다."""
    frequencies = {theme["name"]: theme["score"] for theme in frequency_themes}
    grouped = {}
    for event in events:
        event_score = event.get("event_score", 0)
        if event_score < 70:
            continue
        routed = False
        for name in THEME_ARTICLE_KEYWORDS:
            articles = [article for article in event.get("articles", [])
                        if article_matches_theme(name, article)]
            if not articles:
                continue
            routed = True
            theme = grouped.setdefault(name, {
                "name": name, "score": 0, "event_score": 0,
                "frequency_score": frequencies.get(name, 0),
                "articles": [], "event_keys": [],
                "reason": "고득점 사건의 명시적 분야와 직접 언급 기업 검증",
            })
            theme["score"] = theme["event_score"] = max(theme["score"], event_score)
            for article in articles:
                if article not in theme["articles"]:
                    theme["articles"].append(article)
            key = event.get("event_key")
            if key and key not in theme["event_keys"]:
                theme["event_keys"].append(key)
        if not routed:
            print("사건 분석 경로 없음:", event.get("event_key", ""),
                  event.get("event_title", ""), "점수:", event_score,
                  "사유: 기사 제목에 지원하는 분석 분야 근거 없음")
    return sorted(grouped.values(),
                  key=lambda theme: (theme["event_score"], theme["frequency_score"]),
                  reverse=True)


def article_matches_theme(theme_name, article):
    title = article.get("title", "")
    lower = title.lower()

    if theme_name == "AI":
        exclude_words = [
            "spacex",
            "space stock",
            "rocket",
            "starlink",
        ]

        if any(word in lower for word in exclude_words):
            return False

    keywords = THEME_ARTICLE_KEYWORDS.get(theme_name, [])

    if not keywords:
        expanded = expand_theme_words(theme_name)
        keywords = [str(item).lower() for item in expanded]

    for keyword in keywords:
        keyword = str(keyword).strip().lower()

        if not keyword:
            continue

        if keyword == "ai":
            if re.search(r"\bai\b", lower):
                return True
        elif keyword in lower:
            return True

    return False


def unique_articles_for_theme(theme_name, articles, limit=10):
    result = []
    seen = set()

    for article in articles:
        title = article.get("title", "").strip()
        link = article.get("link", "").strip()

        if not title:
            continue

        key = link or title

        if key in seen:
            continue

        if not article_matches_theme(theme_name, article):
            continue

        seen.add(key)
        result.append(article)

        if len(result) >= limit:
            break

    return result


def make_reason(theme_name, articles):
    us_count = len([
        article
        for article in articles
        if article.get("market") == "US"
    ])

    kr_count = len([
        article
        for article in articles
        if article.get("market") == "KR"
    ])

    if us_count > 0 and kr_count > 0:
        return (
            f"미국뉴스 {us_count}개와 "
            f"국내뉴스 {kr_count}개가 동시에 감지됨"
        )

    if us_count > 0:
        return f"미국뉴스 {us_count}개에서 먼저 감지된 테마"

    return f"국내뉴스 {kr_count}개에서 감지된 테마"


def extract_themes(news):
    counter = Counter()
    theme_articles = {}

    for article in news:
        title = article.get("title", "")
        lower = title.lower()
        market = article.get("market")

        # 대형 기업명 기반 테마 감지
        for company, theme in BIG_PLAYERS.items():
            if company in lower:
                score = 10 if market == "US" else 5

                counter[theme] += score
                theme_articles.setdefault(theme, []).append(article)

        # 개념 키워드 기반 테마 확장
        for phrase, expanded_words in CONCEPT_EXPANSION.items():
            if phrase in lower:
                score = 10 if market == "US" else 5

                # phrase는 감지용 키워드이므로
                # ai, copper 등을 별도 테마로 저장하지 않는다.
                for word in expanded_words:
                    counter[word] += score
                    theme_articles.setdefault(word, []).append(article)

        # 제목 안의 일반 단어 추출
        clean = re.sub(
            r"[^가-힣A-Za-z0-9 ]",
            " ",
            title,
        )

        words = clean.split()

        for word in words:
            word = word.strip()
            lower_word = word.lower()

            if len(word) < 2:
                continue

            # 07, 2026 등 숫자만 있는 단어 제외
            if word.isdigit():
                continue

            if lower_word in STOPWORDS:
                continue

            # AI, ai, Ai를 모두 AI로 통일
            theme_name = "AI" if lower_word == "ai" else word

            score = 2 if market == "US" else 1

            counter[theme_name] += score
            theme_articles.setdefault(
                theme_name,
                [],
            ).append(article)

    themes = []

    for name, score in counter.most_common(20):
        raw_articles = theme_articles.get(name, [])

        articles = unique_articles_for_theme(
            name,
            raw_articles,
            limit=10,
        )

        if not articles:
            continue

        themes.append({
            "name": name,
            "score": score,
            "reason": make_reason(name, articles),
            "articles": articles,
        })

    return themes


def expand_theme_words(theme_name):
    words = {theme_name}

    for word in expand_with_industry_map(theme_name):
        words.add(word)

    lower_theme = theme_name.lower()

    if lower_theme in CONCEPT_EXPANSION:
        for word in CONCEPT_EXPANSION[lower_theme]:
            words.add(word)

    for key, values in CONCEPT_EXPANSION.items():
        if theme_name in values:
            words.add(key)

            for value in values:
                words.add(value)

    return list(words)


def expand_with_industry_map(theme_name):
    words = {theme_name}

    if theme_name in INDUSTRY_MAP:
        for item in INDUSTRY_MAP[theme_name]:
            words.add(item)

    for key, values in INDUSTRY_MAP.items():
        if theme_name in values:
            words.add(key)

            for item in values:
                words.add(item)

    return list(words)
