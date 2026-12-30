import re
import os

from theme_engine import (
    CYBER_SECURITY_EN_KEYWORDS,
    CYBER_SECURITY_EXCLUDE_TITLE_TERMS,
    CYBER_SECURITY_INCIDENT_KEYWORDS,
    DEFENSE_DRONE_EXCLUDE_TITLE_TERMS,
)
from company_identity_engine import mentions_korean_company_english
from dart_disclosure_scanner import dart_disclosure_event_type, DART_EVENT_REASONS

_LOGGED_ARTICLE_ROLES = set()

# INCIDENT(침해사고·정보 유출·보안 규제) 문맥 패턴. 공백을 제거한 본문에 적용한다.
_INCIDENT_KOREAN_PATTERNS = (
    r"보안(?:규제|의무화)",
    r"(?:정보보호|사이버보안|사이버)(?:규제|의무화)",
    r"(?:개인정보|개인신용정보|고객정보|신용정보|정보)[가-힣]{0,4}유출",
    r"(?:보안|정보보호|사이버보안).{0,8}예산.{0,6}(?:확대|증액|편성|증가)",
    r"(?:보안|해킹|사이버|제로데이).{0,10}취약점",
    r"취약점.{0,8}(?:노출|악용|발견|보고|패치|공격|해킹|피해|사고)",
)
_INCIDENT_ENGLISH_PATTERN = re.compile(
    r"\bhack(?:ed|ing|s)?\b|\bcyber[\s-]?attacks?\b"
    r"|\b(?:data|security|personal\s+data)\s+(?:breach|leak)\b"
    r"|\bransomware\b|\bmalware\b|\bspyware\b|\bddos\b|\bzero[\s-]day\b"
    r"|\bpqc\b|\bpost[\s-]quantum\b"
    r"|\bvulnerabilit(?:y|ies)\b.{0,40}\b(?:security|exploit\w*|zero[\s-]day|patch\w*|attack\w*|hack\w*)\b"
    r"|\b(?:security|exploit\w*|zero[\s-]day|patch\w*|attack\w*|hack\w*)\b.{0,40}\bvulnerabilit(?:y|ies)\b"
)


# ---------------------------------------------------------------- INCIDENT 노이즈 필터
# 2026-12-25 실전 로그(Morning Stock Bot run 51712567262)의 B 60 INCIDENT 오탐 3건.
# 1) 보안 솔루션 광고·홍보: '... Ransomware Protection Starts Now With SpyHunter Anti-Malware'
# 2) 뉴스레터·칼럼의 곁가지 언급: 'AI Is Killing Jobs...' 제목과 무관한 요약 문구
#    'Plus, bosses are freaking out about cyberattacks, ...'만으로 Incident가 됐다.
# 3) CSR·시상: '토스증권 보안팀, 해킹방어 대회 상금 600만원 기부'
# 실제 침해사고·유출·규제를 놓치지 않도록 '사건을 보고하는 문장'일 때만 인정한다.

# 광고·홍보 제목의 행동 유도 문구(구매·체험·가입·할인·후원 표시).
_SECURITY_AD_CTA_PATTERNS = (
    r"\bstarts?\s+now\b",
    r"\b(?:free|start)\s+(?:trial|scan|assessment|demo|consultation)\b",
    r"\b(?:download|install|try|buy|shop|order|subscribe)\s+(?:now|today|free|it)\b",
    r"\b(?:learn\s+more|sign\s+up|register\s+now|book\s+a\s+demo|request\s+a\s+demo|contact\s+us)\b",
    r"\b\d+\s*%\s*off\b|\bpromo\s+code\b|\bcoupon\b|\bdiscount\b",
    r"\bsponsored\b|\badvertorial\b|\bpartner\s+content\b|\bpaid\s+post\b",
    r"무료\s*(?:체험|상담|진단|다운로드)|지금\s*(?:시작|신청)|상담\s*문의|도입\s*문의|할인\s*코드",
)
# 보안 제품·솔루션 카테고리 단어(그 자체로는 광고 근거가 아니다).
_SECURITY_PRODUCT_PATTERN = re.compile(
    r"\b(?:anti[-\s]?malware|anti[-\s]?virus|antivirus|ransomware\s+protection|endpoint\s+protection"
    r"|cyber\s*protection|security\s+(?:software|solution|platform|suite)|vpn|password\s+manager)\b"
)
# 제품·솔루션을 파는 홍보 문장(직접 판매·보호 약속).
_SECURITY_AD_PITCH_PATTERNS = (
    r"\bprotect\s+(?:your|yourself|your\s+business|your\s+company|your\s+data)\b",
    r"\bdon'?t\s+let\b.{0,80}\b(?:shut\s+down|ruin|cost\s+you|destroy|steal)\b",
    r"\b(?:protection|security)\s+starts\s+(?:now|here|today|with)\b",
    r"\bwith\s+[a-z0-9][\w.+-]*(?:\s+[a-z0-9][\w.+-]*){0,3}\s+anti[-\s]?malware\b",
    r"\b(?:best|top)\s+(?:anti[-\s]?virus|anti[-\s]?malware|vpn|password\s+manager|security\s+software)\b",
)
# 제품·솔루션 단어 + 독자에게 말을 거는 2인칭 광고 문구.
_SECURITY_AD_AUDIENCE_PATTERN = re.compile(r"\b(?:your|yourself|you)\b")

# CSR·기부·시상·대회·교육 행사 제목 표시.
_INCIDENT_CSR_EVENT_PATTERNS = (
    r"기부|성금|후원|봉사|장학|상금|시상|입상|우승|표창|감사패",
    r"수상(?!한)",
    r"대회|공모전|경진|해커톤|캠프|교육|훈련|연수|세미나|컨퍼런스|박람회|발표회|간담회",
    r"\b(?:donat(?:e|es|ed|ion)|charity|fundraiser|sponsor(?:s|ed|ship)?|scholarship)\b",
    r"\b(?:award(?:s|ed)?|contest|competition|hackathon|ctf|capture\s+the\s+flag)\b",
    r"\b(?:summit|conference|webinar|training|workshop|drill|exercise)\b",
)
# 제목에 실제 피해·사고가 함께 적혔으면 CSR·행사 표시가 있어도 사건으로 본다.
_INCIDENT_HARM_PATTERNS = (
    r"유출|피해|탈취|침해사고|공격|감염|장애|마비|노출|당했|뚫렸|해킹당|사고|적발|검거|체포|기소",
    r"\b(?:breach|leak(?:ed)?|victims?|hit\s+by|suffered)\b",
)

# 요약 스니펫에서 다른 주제를 곁들이는 뉴스레터 문장("Plus, ...")은 사건 근거에서 뺀다.
_SUMMARY_ADDENDUM_PATTERN = re.compile(
    r"^(?:plus|also|and\s+also|in\s+other\s+news|additionally|by\s+the\s+way)\b"
)

# 요약에서만 사건 단어가 잡힐 때는 제목이 그 사건 주제여야 한다.
# (제목이 전혀 다른 주제인 기사의 요약 곁가지 문구로 Incident를 만들지 않는다.)
_INCIDENT_TITLE_CONTEXT_PATTERN = re.compile(
    r"고객|개인정보|개인신용|신용정보|민감정보|정보|데이터|보안|사이버|해킹|침해|유출|공격|취약"
    r"|랜섬|악성|디도스|제로데이|피싱|규제|감독|의무화|전산|네트워크|서버|시스템|계정"
    r"|비밀번호|사고|피해|해커|공지|은행|증권|통신|플랫폼"
    r"|\b(?:cyber|hack\w*|breach\w*|leak\w*|data|secur\w*|privacy|ransom\w*|malware|spyware"
    r"|phishing|ddos|vulnerab\w*|attack\w*|regulat\w*|compliance|incident|outage|server"
    r"|network|system|account|password|bank|financial|disclosure)\b"
)


def _is_security_product_promotion(title):
    """안티멀웨어·보안 솔루션 광고·홍보 기사인지 판별한다(제목 기준).

    제품 단어(antivirus·anti-malware 등)만으로는 광고로 보지 않는다.
    ('Hackers use fake antivirus pop-ups...' 같은 실제 사고 보도는 남긴다.)
    구매·체험 유도 문구, 보호 약속, 'with <제품> anti-malware' 홍보 구조,
    또는 제품 단어 + 2인칭 광고 문구가 함께 있을 때만 홍보로 판별한다.
    """
    if any(re.search(pattern, title) for pattern in _SECURITY_AD_CTA_PATTERNS):
        return True
    if any(re.search(pattern, title) for pattern in _SECURITY_AD_PITCH_PATTERNS):
        return True
    return bool(_SECURITY_PRODUCT_PATTERN.search(title)
                and _SECURITY_AD_AUDIENCE_PATTERN.search(title))


def _is_csr_or_event_notice(title):
    """기부·시상·해킹방어 대회 같은 CSR·행사 기사인지 판별한다(제목 기준)."""
    if not any(re.search(pattern, title) for pattern in _INCIDENT_CSR_EVENT_PATTERNS):
        return False
    return not any(re.search(pattern, title) for pattern in _INCIDENT_HARM_PATTERNS)


def is_cyber_incident_noise_title(title):
    """보안 제품 광고·홍보 또는 CSR·기부·시상·대회 제목인지 판별한다.

    detect_cyber_incident(INCIDENT)와 sector_radar_engine.match_catalyst_news
    (섹터 레이더 촉매)가 같은 노이즈 규칙을 공유한다.
    """
    title_text = normalize_text(title)
    if not title_text:
        return False
    return _is_security_product_promotion(title_text) or _is_csr_or_event_notice(title_text)


def strip_newsletter_addendum(summary):
    """요약 스니펫 중 뉴스레터 곁가지 문장("Plus, ...")을 뺀 본문(소문자 정규화).

    INCIDENT 판별과 섹터 레이더 촉매 매칭이 함께 쓴다.
    """
    spaced = normalize_text(summary)
    if not spaced:
        return ""
    sentences = re.split(r"(?<=[.!?。])\s+|\n+", spaced)
    kept = [s for s in sentences if s.strip() and not _SUMMARY_ADDENDUM_PATTERN.match(s.strip())]
    return " ".join(kept)


def _matches_incident_evidence(text):
    """텍스트 하나에서 침해사고·유출·보안 규제 신호를 찾는다."""
    spaced = normalize_text(text)
    if not spaced:
        return False
    compact = re.sub(r"\s+", "", spaced)
    if any(str(keyword).lower() in compact for keyword in CYBER_SECURITY_INCIDENT_KEYWORDS):
        return True
    if any(re.search(pattern, compact) for pattern in _INCIDENT_KOREAN_PATTERNS):
        return True
    if any(str(term).lower() in spaced for term in CYBER_SECURITY_EN_KEYWORDS):
        return True
    return bool(_INCIDENT_ENGLISH_PATTERN.search(spaced))


def detect_cyber_incident(title, summary=""):
    """침해사고·정보 유출·보안 규제 기사인지 판별한다(INCIDENT 60점 촉매).

    시황('특징주','급등','강세')·정치('안철수','대선','탄핵') 제목은 사건이 아니라
    반응이므로 제외한다(섹터 레이더 촉매 제외 규칙과 같은 목록).

    노이즈 제외(2026-12-25 실전 오탐):
    - 보안 제품 광고·홍보 제목은 사건이 아니다.
    - 기부·시상·대회(해킹방어 대회 상금 기부 등)는 사건이 아니다(실제 피해가 함께 적힌 경우만 허용).
    - 제목에서 사건이 확인되면 인정한다. 제목에 사건 신호가 없어 요약에서만 잡히는 경우에는
      ① 뉴스레터 곁가지 문장("Plus, ...")을 빼고, ② 제목이 그 사건 주제인 기사만 인정한다.
    """
    title_text = normalize_text(title)
    if not title_text:
        return False
    if contains_any(title_text, CYBER_SECURITY_EXCLUDE_TITLE_TERMS):
        return False
    if is_cyber_incident_noise_title(title_text):
        return False
    if _matches_incident_evidence(title):
        return True
    # 제목에 사건 단어가 없을 때: 요약 본문(뉴스레터 곁가지 제외)이 같은 주제일 때만 보조 증거로 쓴다.
    summary_evidence = strip_newsletter_addendum(summary)
    if not summary_evidence:
        return False
    if not _INCIDENT_TITLE_CONTEXT_PATTERN.search(title_text):
        return False
    return _matches_incident_evidence(summary_evidence)


# ---------------------------------------------------------------- 방산·지정학 사건 판별
# 2026-12-29 Morning Stock Bot run 52449372349: 美 쿠바 아바나항 군사시설 공습 보도,
# 한화시스템 차세대 전술통신망 3건 총괄주관기관 선정, 233억 자율전투체계 AI 협약이
# "확인 가능한 실제 행동·변화 없음" / EXPLAINER로 0점 폐기됐다.
# 사이버 INCIDENT(60점 상한, 레이더 관측용)와 같은 방식으로 군사 공습·국방 협약을
# 60점 관측 사건(GEOPOLITICAL / DEFENSE_ORDER)으로 잡고, 의견·칼럼·시황·회고·제품
# 광고·MOU는 노이즈 필터로 거른다.

_DEFENSE_CONSUMER_NOISE_PATTERNS = (
    r"\b(?:best|top)\s+(?:\d+\s+)?(?:drones?|quadcopters?|cameras?)\b",
    r"\bdrone\s+(?:review|reviews|deal|deals|coupon|sale|gift|toy|for\s+(?:kids|beginners|photography))\b",
    r"\b(?:buy|shop|order)\s+(?:a\s+)?(?:drone|quadcopter|toy)\b",
    r"\b(?:drone|quadcopter)\s+(?:racing|show|light\s+show)\b",
    r"\btoy\s+(?:drone|rocket)s?\b",
    r"드론\s*(?:쇼|라이트쇼|축제|체험|교육|아카데미|자격증|동호회)",
)
_DEFENSE_OPINION_OR_RETRO_PATTERNS = (
    r"^\s*(?:why|how|what|when|where)\b",
    r"\b(?:explainer|opinion|editorial|column|analysis|recap|revisit|flashback)\b",
    r"\[[^\]]*(?:칼럼|시론|논단|리포트|인사이트|줌인|포커스)[^\]]*\]",
    r"\b(?:mou|memorandum\s+of\s+understanding)\b",
    r"업무\s*협약|양해\s*각서",
)


def is_defense_event_noise_title(title):
    """군사·국방 사건으로 세지 않을 제목(시황·의견·칼럼·전망·회고·MOU·소비자 제품)인지."""
    title_text = normalize_text(title)
    if not title_text:
        return False
    if contains_any(title_text, DEFENSE_DRONE_EXCLUDE_TITLE_TERMS):
        return True
    if any(re.search(pattern, title_text) for pattern in _DEFENSE_CONSUMER_NOISE_PATTERNS):
        return True
    if any(re.search(pattern, title_text) for pattern in _DEFENSE_OPINION_OR_RETRO_PATTERNS):
        return True
    return False


# 군사 공습·정밀타격·미사일/드론 공격 문맥 패턴. 한국어는 공백을 제거한 본문에 적용한다.
_GEOPOLITICAL_KO_PATTERNS = (
    r"공습",
    r"공중폭격|폭격|포격",
    r"정밀타격|군사타격|군사시설.{0,6}(?:공습|타격|공격)|해군(?:기지|조선소).{0,8}(?:공습|타격|공격)",
    r"미사일(?:공격|발사|타격)|드론(?:공격|타격)|무인기(?:공격|타격)",
    r"군사(?:공격|개입|충돌)|무력(?:공격|사용)|선제타격",
)
_GEOPOLITICAL_EN_PATTERNS = (
    r"\b(?:u\.?s\.?|us|american|israeli|russian|ukrainian|chinese|nato|coalition|military|naval|air|precision|targeted|missile|drone|rocket|airstrike|air[- ]strike)s?\s+(?:strikes?|attacks?|bombings?|bombardments?|raids?)\b",
    r"\b(?:strikes?|struck|hits?|hit|bombed|shelled)\s+(?:on\s+)?(?:cuba|iran|russia|ukraine|israel|gaza|lebanon|syria|yemen|houthis?|taiwan|venezuela|north\s+korea|iraq|kyiv|moscow|tehran|beirut|havana)\b",
    r"\b(?:cuba|iran|russia|ukraine|israel|gaza|lebanon|syria|yemen|houthis?|taiwan|venezuela|north\s+korea|iraq)\s+(?:strikes?|attacks?|bombings?|missile\s+launch\w*)\b",
    r"\b(?:after|amid|before|following|over|against|opposes?|condemns?|backs?|responds?\s+to)\s+(?:the\s+)?(?:u\.?s\.?|us|american|israeli|russian|military)?\s*(?:airstrikes?|air[- ]strikes?|strikes?|missile\s+attacks?|drone\s+attacks?|attacks?)\b",
    r"\b(?:airstrikes?|air[- ]strikes?|missile\s+(?:strike|attack)s?|drone\s+(?:strike|attack)s?|precision\s+strikes?|naval\s+(?:strike|blockade)s?|military\s+(?:strike|operation|action|conflict|attack)s?)\b",
    r"\b(?:fires?|launches?|launched|fired)\s+(?:\w+\s+){0,2}missiles?\b",
    r"\b(?:troops|forces)\s+(?:invade|invaded|enter|entered|cross|crossed|seize[ds]?)\b",
)
_GEOPOLITICAL_TITLE_CONTEXT_PATTERN = re.compile(
    r"공습|폭격|포격|타격|미사일|드론|무인기|군사|전쟁|교전|공격"
    r"|invasion|war|military|troops|missile|drone|airstrike|strike|attack|conflict|defense|navy|naval|bomb"
)


def _matches_geopolitical_strike(text):
    """텍스트 하나에서 군사 공습·정밀타격·미사일/드론 공격 신호를 찾는다."""
    spaced = normalize_text(text)
    if not spaced:
        return False
    compact = re.sub(r"\s+", "", spaced)
    if any(re.search(pattern, compact) for pattern in _GEOPOLITICAL_KO_PATTERNS):
        return True
    return any(re.search(pattern, spaced) for pattern in _GEOPOLITICAL_EN_PATTERNS)


def detect_geopolitical_strike(title, summary=""):
    """군사 공습·정밀타격·미사일/드론 공격 보도인지 판별한다(GEOPOLITICAL 60점 촉매).

    시황·정치 테마·의견·칼럼·전망·회고 제목은 제외한다.
    제목에서 사건이 확인되면 인정하고, 요약에서만 잡히면 제목이 같은 사건 주제일 때만 인정한다.
    """
    title_text = normalize_text(title)
    if not title_text:
        return False
    if contains_any(title_text, CYBER_SECURITY_EXCLUDE_TITLE_TERMS):
        return False
    if is_defense_event_noise_title(title_text):
        return False
    if _matches_geopolitical_strike(title_text):
        return True
    summary_text = strip_newsletter_addendum(summary)
    if not summary_text:
        return False
    if not _GEOPOLITICAL_TITLE_CONTEXT_PATTERN.search(title_text):
        return False
    return _matches_geopolitical_strike(summary_text)


# 국방 R&D·전술통신망·자율전투체계 협약·수주 문맥: 국방 맥락 + 실제 행동(협약·수주·선정·개발).
_DEFENSE_ORDER_KO_CONTEXT = (
    "국방", "방위사업청", "방위산업", "방산", "전술통신", "전술 통신", "자율전투",
    "자율 전투", "전투체계", "무인체계", "무인기", "드론", "대드론", "미사일",
    "국방기술진흥연구소", "군수", "함정", "레이더",
)
_DEFENSE_ORDER_KO_ACTIONS = (
    "협약", "계약", "수주", "발주", "선정", "낙찰", "체결", "양산", "납품", "공급",
    "개발 착수", "개발착수", "개발", "도입",
)
_DEFENSE_ORDER_EN_CONTEXT = re.compile(
    r"\b(?:defense\s+(?:ministry|contract|contractor|order|deal|firm|company|ai|r&d|budget|industry)"
    r"|pentagon|dapa|defense\s+acquisition|military\s+contract|arms\s+deal|weapons\s+deal"
    r"|missile\s+defense|air\s+defen[cs]e|counter[- ]drone|drone\s+(?:contract|deal|order)"
    r"|tactical\s+network|autonomous\s+combat)\b"
)
_DEFENSE_ORDER_EN_ACTION = re.compile(
    r"\b(?:wins?|won|awarded|signs?|signed|secures?|secured|lands?|landed|receives?|received"
    r"|contract|contracts|order|orders|agreement|deal)\b"
)
_DEFENSE_ORDER_TITLE_CONTEXT_PATTERN = re.compile(
    r"국방|방산|방위|전술\s*통신|자율\s*전투|전투체계|무인|드론|미사일|군수|함정|레이더"
    r"|defense|defence|military|pentagon|drone|missile|weapon|arms|navy|naval|combat|tactical"
)


def _matches_defense_order_text(text):
    spaced = normalize_text(text)
    if not spaced:
        return False
    compact = re.sub(r"\s+", "", spaced)
    has_ko_context = any(term.replace(" ", "") in compact for term in _DEFENSE_ORDER_KO_CONTEXT)
    has_ko_action = any(term.replace(" ", "") in compact for term in _DEFENSE_ORDER_KO_ACTIONS)
    if has_ko_context and has_ko_action:
        return True
    return bool(_DEFENSE_ORDER_EN_CONTEXT.search(spaced) and _DEFENSE_ORDER_EN_ACTION.search(spaced))


def detect_defense_order(title, summary=""):
    """국방 R&D·전술통신망·자율전투체계 협약·수주 보도인지 판별한다(DEFENSE_ORDER 60점 촉매).

    국방 맥락(국방·방산·전술통신·자율전투·드론·미사일 등)과 실제 행동(협약·수주·선정·
    개발 착수 등)이 함께 있어야 한다. 시황·의견·전망·회고·업무협약(MOU)은 제외한다.
    """
    title_text = normalize_text(title)
    if not title_text:
        return False
    if contains_any(title_text, CYBER_SECURITY_EXCLUDE_TITLE_TERMS):
        return False
    if is_defense_event_noise_title(title_text):
        return False
    if _matches_defense_order_text(title_text):
        return True
    summary_text = strip_newsletter_addendum(summary)
    if not summary_text:
        return False
    if not _DEFENSE_ORDER_TITLE_CONTEXT_PATTERN.search(title_text):
        return False
    return _matches_defense_order_text(summary_text)


# ---------------------------------------------------------
# ORION Event Understanding Engine v1
#
# 목적:
# 단순히 AI, 투자, 반도체 같은 단어가 있다고 사건으로 만들지 않는다.
#
# 반드시
# "실제로 무엇인가 발생했는가?"
# 를 먼저 판단한다.
# ---------------------------------------------------------


def normalize_text(text):
    return re.sub(
        r"\s+",
        " ",
        str(text or "").lower()
    ).strip()


def is_personal_investment_explainer(title):
    """Investor allocation instructions are not a corporate spending event."""
    title = normalize_text(title).replace('’', "'")
    # First-person hypothetical allocation is advice, not issuer CAPEX. (PR #62)
    if re.search(r"^if (?:i|you|we) (?:only )?had\b.{0,120}\b(?:invest|buy|hold)\b", title):
        return True
    # '3 Ways to Invest…', 'Got $5,000 to Invest?' 같은 개인 배분 안내
    if re.search(
        r"^(?:\d+|one|two|three|four|five|several|some)\s+"
        r"(?:best\s+|great\s+|easy\s+|smart\s+|top\s+)?"
        r"(?:ways?|stocks?|etfs?|things?|moves?)\s+to\s+(?:invest|buy|own)\b",
        title):
        return True
    if re.search(
        r"\b(?:got|have|having|with|investing|invest)\s+\$?[\d,.]+\s*"
        r"(?:bucks|dollars|won|만원|원)?\s*(?:to|and\s+want\s+to)\s+invest\b", title):
        return True
    if re.search(r"\b(?:how|where)\s+(?:i|you|we|to)\s+(?:should\s+)?(?:invest|allocate|put)\b", title):
        return True
    return bool(re.search(
        r"^(?:here(?:'s| is)\s+)?how much\b.{0,100}\b(?:invest|investment)\b"
        r"|\byou(?:'d| would)?\s+(?:would\s+)?need\s+to\s+invest\b"
        r"|\b(?:best|better|smartest)\s+ways?\s+to\s+invest\b"
        r"|\bif i (?:only )?had\b.{0,65}\binvest\b.{0,65}\bi(?:'d| would)\s+buy\b", title))


def contains_any(text, patterns):
    return any(
        pattern.lower() in text
        for pattern in patterns
    )

def has_signed_acquisition_agreement(text):
    """체결된 기업 인수 계약. 일반 물품 구매 및 거래 종결과 구별한다."""
    for sentence in re.split(r"(?<=[.!?。])\s+|[\n;]", normalize_text(text)):
        if has_unconfirmed_transaction(sentence):
            continue
        match = re.search(
            r"\b(?:signed|signs|entered into|enters into)\s+"
            r"(?:(?:a|an|the|definitive|binding)\s+){0,3}"
            r"(?P<kind>(?:(?:merger|acquisition)\s+)?)"
            r"(?:agreement|deal)\s+to\s+(?:buy|acquire)\s+(?P<target>.{1,240})",
            sentence,
        )
        if not match:
            continue
        # 'buy electricity from a power company'의 판매자를 인수 대상으로 빌리지 않는다.
        target = re.split(r"\b(?:for|from|with|to|and|as)\b", match['target'])[0]
        corporate_target = re.search(
            r"\b(?:compan(?:y|ies)|startups?|firms?|makers?|shares|stake)\b"
            r"|\bbusiness(?:\s+unit)?\s*[,.]?$", target,
        )
        transaction_terms = re.search(r"\bincluding debt\b|\bshareholders?\b", match['target'])
        if match['kind'] or corporate_target or transaction_terms:
            return True
    return False


# ---------------------------------------------------------------- 2단계 오탐 필터
# 2026-12-29 실전 A등급 오탐: 인물 인터뷰·경고·전망의 '설비투자'를 확정 CAPEX로,
# 임원 근로계약 수정을 상업 CONTRACT로, 국내 상장사와 무관한 해외 내수 M&A를
# 핵심 사건으로 올렸다. 실제 행동 기사는 그대로 통과시키는 최소 규칙만 둔다.
_CAPEX_COMMENTARY_PATTERN = re.compile(
    r"거품|정점|경고|우려|전망|예측|가능성"
    r"|(?:을|를|ㄹ)\s*수\s*도"
    r"|(?:될|할)\s*수\s*(?:도|있다|있어|있지만)"
    r"|\b(?:bubble|peak(?:ing|ed)?|warning|warns?|warned|outlook|forecast|expected\s+to)\b"
)
_CAPEX_QUOTE_FORECAST = re.compile(
    r'["“][^"”]*(?:것(?:으로|이|다|이다)?|수\s*있|수\s*도|줄\s*것|전망|예상|우려|경고|거품)[^"”]*["”]'
)


def is_capex_commentary_context(title):
    """확정 투자 발표가 아닌 인터뷰·의견·거품 경고·정점 전망인지 판별한다."""
    title_text = normalize_text(title)
    return bool(_CAPEX_COMMENTARY_PATTERN.search(title_text)
                or _CAPEX_QUOTE_FORECAST.search(title_text))


# ---------------------------------------------------------------- 투자 유치·펀딩 라운드
# 2026-12-30 실전 오탐: "취침 전 음료 만든 로맨시브, 올해 40억원 투자 유치...누적 51억원".
# 비상장 스타트업·벤처가 자금을 '투자 유치'하는 펀딩·라운드 기사는 상장사의
# 설비투자(공장·장비 지출, CAPEX)가 아니므로 사건으로 보지 않는다.
_FUNDING_ROUND_KO_PATTERN = re.compile(
    r"투자\s*유치|투자유치|투자\s*받"
    r"|(?:시드|프리\s*[A-D](?![A-Za-z])|엔젤|벤처)\s*(?:라운드|투자|펀딩)"
    r"|(?:투자|유치|펀딩)\s*라운드"
    r"|펀딩\s*(?:라운드|유치|완료|성공)"
    r"|시리즈\s*[A-Ea-e](?![A-Za-z]).{0,25}(?:투자|유치|라운드|펀딩)"
    r"|(?:투자|유치|라운드|펀딩).{0,25}시리즈\s*[A-Ea-e](?![A-Za-z])"
    r"|(?:프리\s*[A-D](?![A-Za-z])|프리시드).{0,20}(?:투자|유치|라운드|펀딩)"
    r"|(?:투자|유치|라운드|펀딩).{0,20}(?:프리\s*[A-D](?![A-Za-z])|프리시드)"
    r"|기업가치.{0,20}(?:투자\s*유치|펀딩|라운드)"
)
_FUNDING_ROUND_EN_PATTERN = re.compile(
    r"\b(?:seed|pre[-\s]?seed|pre[-\s]?series\s+[a-e]|series\s+[a-e])\b"
    r".{0,30}\b(?:funding|round|investment|financing|raises?|raised|capital)\b"
    r"|\b(?:funding|financing|seed|early[-\s]stage)\s+round\b"
    r"|\b(?:raises?|raised|raising|secures?|secured|closes?|closed)\b"
    r".{0,40}(?:\$|€|£|₩|usd|krw)\s?[\d,.]+\s*(?:m|mn|million|b|bn|billion|k)?\b"
    r".{0,50}\b(?:funding|round|series\s+[a-e]|seed|valuation)\b"
    r"|\b(?:raises?|raised|raising|secures?|secured|closes?|closed)\b"
    r".{0,30}(?:\$|€|£|₩|usd|krw)\s?[\d,.]+\s*(?:m|mn|million|b|bn|billion|k)\b"
)


def is_funding_round_context(title):
    """비상장 스타트업·벤처의 투자 유치·펀딩 라운드 제목인지 판별한다."""
    title_text = normalize_text(title)
    if not title_text:
        return False
    return bool(_FUNDING_ROUND_KO_PATTERN.search(title_text)
                or _FUNDING_ROUND_EN_PATTERN.search(title_text))


_EMPLOYMENT_AGREEMENT_PATTERN = re.compile(
    r"\bemployment\s+(?:agreement|contract)\b"
    r"|\b(?:separation|severance|retention)\s+(?:agreement|plan)\b"
    r"|\b(?:separation|severance|offer)\s+letter\b"
    r"|\bexecutive\s+(?:compensation|severance|employment)\b"
    r"|\bcompensation\s+(?:agreement|plan|package|arrangement)\b"
    r"|\b(?:amendment|amended|amends)\s+to\s+(?:the\s+)?employment\b"
    r"|근로\s*계약|고용\s*계약|임원\s*보상|퇴직\s*급여|퇴직금|연봉\s*계약|성과급\s*계약"
)
_EXECUTIVE_ROLE_PATTERN = re.compile(
    r"\b(?:CEO|CFO|COO|CTO|CMO|CIO|CHRO|Chief\s+(?:Executive|Financial|Operating|Technology|Marketing|Information|Human\s+Resources)\s+Officer)\b"
    r"|최고경영자|최고재무책임자|최고기술책임자|대표이사|임원"
)
_EXECUTIVE_PAY_PATTERN = re.compile(
    r"\b(?:employment|compensation|salary|bonus|severance|equity\s+award|stock\s+options?|amendment|amended|amends)\b"
    r"|연봉|보상|근로|퇴직"
)


def is_executive_employment_agreement_context(title, summary=""):
    """임원 고용·연봉·근로계약(수정)을 상업 수주·공급 CONTRACT로 보지 않는다."""
    text = f"{normalize_text(title)} {normalize_text(summary)}".strip()
    if _EMPLOYMENT_AGREEMENT_PATTERN.search(text):
        return True
    for sentence in re.split(r"(?<=[.!?。])\s+|[\n;]", text):
        if (_EXECUTIVE_ROLE_PATTERN.search(sentence)
                and _EXECUTIVE_PAY_PATTERN.search(sentence)):
            return True
    return False


# 해외 내수 M&A(병원·리테일·보험 등) 중 국내 상장사와 연결이 없는 사건을 거른다.
# 반도체·AI·방산·빅테크 등 전략 섹터와 한국 기업 당사자 M&A는 그대로 둔다.
_FOREIGN_DOMESTIC_MA_SECTOR = re.compile(
    r"health|\bsurg\w*|\bmedical\b|\bhospital\w*|\bclinic\w*|\bdental\b|\bphysician\w*"
    r"|\binsur\w*|\bretail\w*|\bsupermarket\w*|\bgrocer\w*|\brestaurant\w*"
    r"|\bpharmac\w*|\bhotel\w*|\bresort\w*|\bcasino\w*",
    re.I,
)
_STRATEGIC_MA_SECTOR = re.compile(
    r"\b(?:semiconductor\w*|chips?|chipmaker\w*|foundry\w*|wafers?|hbm\w*|dram|nand|"
    r"artificial\s+intelligence|ai|machine\s+learning|data\s+cent(?:er|re)\w*|cloud\w*|"
    r"defen[cs]e|aerospace|drone\w*|missile\w*|weapons?|batter\w*|electric\s+vehicle\w*|ev|"
    r"nuclear|smr|hydrogen|power\s+grid|transformer\w*|biotech\w*|biologics?|pharma\w*|"
    r"cdmo|genomic\w*|nvidia|microsoft|alphabet|google|amazon|apple|meta|tesla|broadcom|"
    r"amd|intel|tsmc|openai|oracle|salesforce|palantir|qualcomm|micron|asml|samsung|"
    r"sk\s+hynix|hanwha|hyundai|lg\s+energy|posco|celltrion)\b",
    re.I,
)


def is_unlinked_foreign_domestic_ma(title, summary=""):
    """국내 상장사와 연결 없는 해외 내수 M&A인지 판별한다(영문 제목 기준)."""
    title_text = normalize_text(title)
    if not title_text or re.search(r"[가-힣]", title_text):
        return False
    summary_text = normalize_text(summary)
    text = f"{title_text} {summary_text}".strip()
    if _STRATEGIC_MA_SECTOR.search(title_text) or mentions_korean_company_english(text):
        return False
    return bool(_FOREIGN_DOMESTIC_MA_SECTOR.search(title_text)
                or _FOREIGN_DOMESTIC_MA_SECTOR.search(summary_text))


def has_speculative_context(text):
    """
    실제 확정 사건이 아니라
    전망·가능성·우려·가정·분석 문맥인지 판별
    """

    speculative_patterns = [
        # 한국어
        "가능성",
        "가능성이",
        "전망이다",
        "전망된다",
        "전망",
        "예상된다",
        "예상",
        "우려",
        "기대된다",
        "기대",
        "관측",
        "될 수",
        "할 수",
        "주간증시전망",

        # 영어
        "could",
        "may ",
        "might",
        "potential",
        "possibly",
        "expected to",
        "could happen",
        "what happens if",
    ]

    return contains_any(
        text,
        speculative_patterns
    )


def is_analysis_article(title):
    """
    새로운 사건 발표가 아니라
    분석·전망·시장반응·해설 성격의 기사인지 판별한다.

    핵심 원칙:
    사건 관련 단어가 포함되어 있어도
    기사 자체의 목적이 '새 사건 발표'가 아니면
    Event Engine으로 내려보내지 않는다.
    """

    title = normalize_text(title)

    # =====================================================
    # 1. 투자 분석 / 전망
    # =====================================================

    analysis_patterns = [
        "biggest risk",
        "risk facing",
        "what happens if",
        "is it a buy",
        "should you buy",
        "prediction:",
        "what to do now",
        "outlook",

        "투자의견",
        "목표주가",
        "주간증시전망",
        "증시전망",
    ]

    if contains_any(title, analysis_patterns):
        return True

    # =====================================================
    # 2. 시장·주가 반응 기사
    #
    # 기업의 새로운 행동이 아니라
    # 이미 존재하는 재료에 주가가 반응한 기사
    # =====================================================

    market_reaction_patterns = [
        "[특징주]",
        "특징주]",
        "[종목",
        "급등",
        "급락",
        "상한가",
        "하한가",
    ]

    if contains_any(title, market_reaction_patterns):
        return True

    # 퍼센트 주가 움직임 표현
    # 예: 12%대↑ / 8%↓ / 15% 상승
    if re.search(
        r"\d+(?:\.\d+)?\s*%[^가-힣A-Za-z0-9]{0,5}"
        r"(↑|↓|상승|하락|급등|급락)",
        title
    ):
        return True

    # =====================================================
    # 3. 비교 / 해설형 제목
    # =====================================================

    explainer_patterns = [
        "comparing",
        "comparison",
        "what it means",
        "here's why",
        "here’s why",
    ]

    if contains_any(title, explainer_patterns):
        return True

    return False
    
def has_unconfirmed_transaction(text):
    """협상·미체결·비구속 약정·미확인 보도를 확정 거래로 승격하지 않는다.

    문장 단위의 보수적 필터다. 다른 문장의 계약으로 이 문장의 거래를
    확정하거나, 익명 보도를 허위라고 판정하는 기능은 아니다.
    """
    text = normalize_text(text)
    transaction = r"(?:invest\w*|acquir\w*|acquisition|merger|buy|contract|agreement|deal|factory|plant|투자|인수|합병|계약|수주|공장)"
    uncertainty = r"(?:in talks|negotiat\w*|considering|exploring|seeking|검토|협상|논의|미확정)"
    patterns = [
        rf"{uncertainty}.{{0,100}}{transaction}",
        rf"{transaction}.{{0,50}}{uncertainty}",
        # 'not only'는 추가 행동을 강조하는 표현이다. 별도의 not/denial은 계속 검사한다.
        rf"(?:\bnot\b(?!\s+only\b)|\b(?:never|denied|denies)\b).{{0,60}}{transaction}",
        # ASCII/스마트 따옴표 부정 축약형도 'not'과 같은 미체결 근거다. (PR #33)
        rf"\b(?:(?:isn|aren|wasn|weren|don|doesn|didn|hasn|haven|hadn|won|wouldn|can|couldn|shouldn|mustn)['’]t|cannot)\b.{{0,60}}{transaction}",
        # 체결 막바지·임박·초읽기·눈앞은 확정 거래가 아니다.
        rf"(?:막바지|임박|초읽기|눈앞(?:에|을|이)?\s*(?:두고|둔)?).{{0,40}}{transaction}",
        rf"{transaction}.{{0,25}}(?:막바지|임박|초읽기|눈앞)",
        # '공급 추진'처럼 계획 단계인 거래
        r"(?:체결|납품|공급|수주|계약|인수|합병)\s*(?:을|를|이|가)?\s*추진",
        r"\bsigned\s+no\s+(?:\w+\s+){0,3}(?:contract|agreement)\b",
        r"\b(?:expects? to|plans? to|seeks? to|aims? to|hopes? to|will|may|might|could)\s+sign\b.{0,80}\b(?:contract|agreement|deal)\b",
        r"(?:계약|투자|인수|수주).{0,30}(?:체결하지|확정되지|사실무근|부인|체결\s*예정)",
        # 계약 체결 '의향'만 제외한다. 체결 후 별도 증설/수주 목표를 빌리지 않는다.
        r"계약(?:을|를)?\s*(?:체결(?:을)?\s*(?:위한\s*)?)?"
        r"(?:추진|목표|협의\s*중)",
        rf"(?:memorandum of understanding|letter of intent|non.binding|\bmou\b|양해각서).{{0,100}}{transaction}",
        rf"{transaction}.{{0,100}}(?:memorandum of understanding|letter of intent|non.binding|\bmou\b|양해각서)",
        rf"(?:reportedly|sources? say|according to sources).{{0,120}}{transaction}",
        rf"{transaction}.{{0,160}}(?:reportedly|sources? say|according to sources)",
    ]
    return any(
        re.search(pattern, sentence)
        for sentence in re.split(r"(?<=[.!?。])\s+|;", text)
        for pattern in patterns
    )


def has_contract_cancellation_context(text):
    """계약 해소 문맥은 신규 수주로 승격하지 않는다. 확정성 판정은 별개다."""
    text = normalize_text(text)
    patterns = [
        r'(?:계약|협약|수주|발주).{0,12}(?:해제|해지|취소|철회|파기)'
        r'(?!\s*(?:조건|조항|없이|하지|되지))',
        r'\b(?:cancels?|cancelled|canceled|cancelling|canceling|terminates?|terminated|'
        r'terminating|rescinds?|rescinded)\b.{0,60}\b(?:contracts?|agreements?|orders?)\b',
        r'\b(?:contracts?|agreements?|orders?)\b.{0,40}\b(?:cancelled|canceled|terminated|rescinded)\b',
        r'\b(?:cancellation|termination|rescission) of\b.{0,40}\b(?:contracts?|agreements?|orders?)\b',
    ]
    return any(re.search(pattern, sentence)
               for sentence in re.split(r'(?<=[.!?。])\s+|[;…]|\.{2,}|(?<!\d),(?!\d)', text)
               for pattern in patterns)


def has_investment_cancellation_context(text):
    """취소·철회된 투자/증설을 신규 CAPEX 수혜 근거로 사용하지 않는다.

    계약 취소와 별도 역할로 남긴다. 쉼표/문장 경계를 넘어 다른 행동의
    취소를 빌리지 않으며, 부정적 사건 자체를 허위라고 판단하지 않는다.
    """
    text = normalize_text(text)
    investment = r'\b(?:invest(?:ment|ments)?|capex|capital spending|new (?:plant|factory)|factory expansion)\b'
    reversal = r'\b(?:cancels?|cancelled|canceled|abandons?|abandoned|scraps?|scrapped|shelves?|shelved)\b'
    # 다른 행동/대상을 거쳐 투자 명사를 연결하지 않는다.
    gap = r'(?:(?!\b(?:announces?|signs?|concert|conference|ceremony)\b).){0,80}'
    korean_investment = r'(?:투자|공장\s*(?:신설|증설)|생산시설\s*증설)'
    korean_reversal = r'(?:취소|철회|백지화|중단)(?!\s*(?:조건|조항|없이|하지|되지))'
    patterns = [
        reversal + gap + investment,
        investment + gap + r'\b(?:cancelled|canceled|abandoned|scrapped|shelved)\b',
        r'\b(?:cancellation|abandonment) of\b' + gap + investment,
        korean_investment + r'.{0,25}' + korean_reversal,
        r'(?:취소한|철회한|백지화한|중단한)\s*.{0,20}' + korean_investment,
    ]
    return any(re.search(pattern, clause)
               for clause in re.split(r'(?<=[.!?。])\s+|[;…]|\.{2,}|(?<!\d),(?!\d)', text)
               for pattern in patterns)


def has_direct_us_rate_decision_title(title):
    """요약의 배경 언급을 빌리지 않고 제목에 직접 드러난 미국 금리 결정만 허용."""
    title = normalize_text(title)
    title = re.sub(r'^(?:\[(?:속보|breaking)\]\s*|breaking\s*:\s*)', '', title)
    if '?' in title or has_speculative_context(title) or re.search(
        r'\b(?:expects?|expected|predicts?|bets?|previously|last year|last month|'
        r'not|never|denies|denied|didn.t|won.t|would|if)\b|지난|과거|하지 않|안 했|부인|철회|취소', title
    ):
        return False
    english = re.search(
        r'^(?:the\s+)?(?:federal reserve|fed|fomc)\s+(?:has\s+)?'
        r'(?:cuts?\s+(?:interest\s+)?rates\b|raises?\s+(?:interest\s+)?rates\b|'
        r'(?:holds?|keeps?)\s+(?:interest\s+)?rates\s+(?:steady|unchanged)\b)', title
    )
    korean = re.search(
        r'^(?:(?:미국|美|미)\s*,?\s*|(?:(?:미국|미)\s*)?'
        r'(?:연준|연방준비제도|fomc)(?:은|이)?\s*,?\s*)'
        r'(?:기준)?금리\s*(?:를\s*)?(?:[0-9.,%pＰ포인트]+\s*)?'
        r'(?:인하|인상|동결)(?:\b|했다|한다|결정|을|에|…|·|,|$)', title
    )
    return bool(english or korean)


def has_direct_policy_action_title(title):
    """정책 명사·배경 설명 대신 제목의 실제 발표/시행 행동을 요구한다."""
    title = normalize_text(title)
    if not title or '?' in title or '？' in title:
        return False
    if re.search(
        r"\b(?:no sign of|no signs of|not|never|denies?|denied|may|might|could|would|"
        r"considering|expected to|plans? to|threatens? to|last year|previously)\b|"
        r"징후\s*없|부과하지|시행하지|검토|가능성|전망|예정|지난해|작년|여부", title
    ):
        return False
    policy = r"(?:tariffs?|export (?:restrictions?|ban)|sanctions?)"
    action = r"(?:imposes?|imposed|announces?|announced|raises?|raised|cuts?|cut|"
    action += r"implements?|implemented|enacts?|enacted|lifts?|lifted)"
    return bool(
        re.search(r"\b" + action + r"\b.{0,60}\b" + policy + r"\b", title)
        or re.search(r"\b" + policy + r"\b.{0,35}\b(?:takes? effect|took effect|"
                     r"comes? into force|came into force|is imposed|are imposed)\b", title)
        or re.search(r"(?:관세|수출\s*(?:규제|제한|금지)|제재).{0,25}"
                     r"(?:부과|인상|인하|발표|시행|발효|해제|철회)", title)
    )


def earnings_context_without_benchmark(title):
    """실적 제목에서 결과 비교인 '예상 상회/하회'만 전망 검사에서 분리.

    원문·숫자는 바꾸지 않으며, 전망/가능성/예상 발표 등 다른 미래 표현은
    그대로 둔다. '예상 상회할'처럼 미래형으로 이어지는 표현도 지우지 않는다.
    """
    title = normalize_text(title)
    if not (re.search(r'(?:[1-4]분기|상반기|하반기|연간|(?:1[0-2]|[1-9])월)', title)
            and re.search(r'매출|영업이익|순이익|순익|실적', title)):
        return title
    return re.sub(
        r'(?:시장\s*)?예상(?:치)?(?:를|을)?\s*(?:크게\s*)?'
        r'(?:(?:상회|하회)(?:했다|해|한)?|웃돌았다|밑돌았다|웃돌아|밑돌아)(?![가-힣])',
        '실적 비교', title)


SUMMARY_SIGNED = re.compile(
    r"\b(?:signed|signs|executed|awarded|won|secured|entered into)\b"
    r"|(?:체결(?:했|하였|했다|됐|되었다|함|한)|맺었|맺었다|수주(?:했|하였|했다|함)|납품(?:했|하기로|계약을))",
    re.I)
SUMMARY_AMOUNT = re.compile(
    r"\d[\d,.]*\s*(?:억원|억|조원|조|만원|달러|억달러|만달러|원)"
    r"|\$\s?\d[\d,.]*|\b(?:KRW|USD)\s?:?\s?[\d,.]+", re.I)
SUMMARY_PARTY = re.compile(r"(?:와|과|에게|에)\s|\bwith\b", re.I)
SUMMARY_CONTRACT = re.compile(r"계약|공급|납품|contract|agreement|order", re.I)
SUMMARY_PAST = re.compile(
    r"지난해|작년|과거|지난달|last year|previously|earlier this year"
    r"|memorandum of understanding|non.binding|\bmou\b|양해각서", re.I)


def sentence_confirms(text, pattern):
    """문장 단위로 확정 문장만 인정한다(미확정·해지·과거 문장 제외).

    제목+요약 전체 문자열 하나에서 정규식을 돌리면 다른 문장의 미확정 표현을
    놓치거나, 요약의 과거 계약을 현재 사건으로 승격하게 된다.
    """
    for sentence in re.split(r"(?<=[.!?。])\s+|[\n;]", normalize_text(text)):
        sentence = sentence.strip()
        if not sentence:
            continue
        if has_unconfirmed_transaction(sentence) or has_contract_cancellation_context(sentence):
            continue
        if SUMMARY_PAST.search(sentence):
            continue
        if re.search(pattern, sentence, re.I):
            return sentence
    return ''


def summary_contract_evidence(summary):
    """요약 본문은 같은 문장 안에 체결 동사와 금액(또는 상대방)이 있을 때만 근거로 인정.

    제목에 없는 계약을 요약의 한 구절('공급 계약 조건', '대출 공급' 등)로
    승격하지 않는다. 확인된 문장을 돌려주고, 아니면 빈 문자열.
    """
    for sentence in re.split(r"(?<=[.!?。])\s+|[\n;]", normalize_text(summary)):
        sentence = sentence.strip()
        if not sentence or not SUMMARY_CONTRACT.search(sentence):
            continue
        if has_unconfirmed_transaction(sentence) or has_contract_cancellation_context(sentence):
            continue
        if SUMMARY_PAST.search(sentence):
            continue
        if not SUMMARY_SIGNED.search(sentence):
            continue
        if not (SUMMARY_AMOUNT.search(sentence) or _named_counterparty(sentence)
                or _named_actor(sentence)):
            continue
        return sentence
    return ''


def _named_actor(sentence):
    """문장 첫머리의 행위 주체가 직접 체결한 문장인지."""
    korean = re.match(r"^[가-힣A-Za-z][가-힣A-Za-z0-9&.\-]{0,20}(?:는|은|이|가)\s", sentence)
    english = re.match(
        r"^(?:the\s+)?[a-z][\w&.\-]*(?:\s+[\w&.\-]+){0,5}\s+"
        r"(?:not only\s+|has\s+|have\s+)?(?:signed|signs|won|secured|entered into)\b",
        sentence)
    return bool(korean or english)


def _named_counterparty(sentence):
    """금액 대신 '상대방 + 조사/with'가 같은 문장에 있는지(숫자·금액명사 제외)."""
    for match in SUMMARY_PARTY.finditer(sentence):
        token = re.search(r"([가-힣A-Za-z][가-힣A-Za-z0-9&.\-]{0,24})\s*$",
                          sentence[:match.start()])
        if not token:
            continue
        word = token.group(1).strip()
        if re.fullmatch(r"[\d,.\s억조만천원달러]+", word):
            continue
        return True
    return bool(re.search(r"\bwith\s+(?:a|an|the|its|new|\w+)\s+\w+", sentence))


CONTRACT_UNCERTAIN_TITLE = [
    "막바지", "임박", "초읽기", "눈앞", "추진", "검토", "가능성", "전망",
    "예상", "계획", "예정", "우려", "협상", "논의", "협의 중",
]
# '체결 후 공장 증설 추진'처럼 뒤에 이어지는 다른 행동은 계약의 미확정이 아니다.
SEQUENCE_CUT = re.compile(r"후\s|뒤|이후|후속|and then|\bthen\b")


def contract_uncertain_near(title, patterns):
    """계약 표현에 붙은 미확정 어구만 본다(제목 전체 단어 검사 아님)."""
    for pattern in patterns:
        for match in re.finditer(re.escape(pattern), title):
            tail = title[match.end(): match.end() + 24]
            cut = SEQUENCE_CUT.search(tail)
            if cut:
                tail = tail[:cut.start()]
            head = title[max(0, match.start() - 12): match.start()]
            if any(word in tail or word in head for word in CONTRACT_UNCERTAIN_TITLE):
                return True
    return False


def classify_article_role(title, summary=""):
    """
    기사 자체의 역할을 먼저 판별한다.

    반환값:
    EVENT_CANDIDATE (아직 실제 사건으로 확정한 것이 아님)
    ANALYSIS
    OUTLOOK
    MARKET_REACTION
    EXPLAINER
    LIFESTYLE
    UNCONFIRMED_TRANSACTION
    CONTRACT_CANCELLATION_CONTEXT
    INVESTMENT_CANCELLATION_CONTEXT
    """

    title = normalize_text(title)
    if is_personal_investment_explainer(title):
        return 'ANALYSIS'
    summary = normalize_text(summary)
    text = f"{title} {summary}".strip()

    # 투자 목록·매수 조언은 본문에 관련 기업이 등장해도 사건 기사가 아니다.
    recommendation_patterns = [
        r"\bstocks?\s+to\s+(?:buy|own|watch)\b",
        r"\b(?:stocks?|etfs?)\b.*\b(?:worth owning|worth buying|to own)\b",
        r"\bshould you(?: really)? buy\b",
        r"\bhow to invest\b",
        r"\b(?:best|top|unique)\s+etfs?\b.*\b(?:momentum|buy|own)\b",
        r"추천주|매수 추천|주목할 종목|투자 포인트|사야 할까|살까",
        r"(?:은행\s*)?예금보다\s*(?:낫|좋)",
        r"배당\s*쏠쏠|배당.{0,12}(?:매력적인|매력적|챙길\s*종목)",
    ]
    if any(re.search(pattern, title) for pattern in recommendation_patterns):
        return "ANALYSIS"

    # 주가에 대한 위험·장애물 의견은 요약의 과거 실적·계약으로 되살리지 않는다.
    # 위험 단어만 보지 않고 의견 동사 + 위험 대상이 주가인 제목에 한정한다.
    if re.search(
        r"\b(?:sees?|warns? of|flags?|highlights?)\s+"
        r"(?:(?:a|an|new|fresh|another|major|growing|more)\s+){0,3}"
        r"(?:hurdles?|headwinds?|risks?|challenges?)\s+(?:for|to|facing)\b"
        r".{0,100}\b(?:stocks?|shares|share price)\b",
        title,
    ):
        return "ANALYSIS"

    # 실적 수치 자체의 발표와, 실적이 주가에 미칠 영향을 설명하는 글을 구분한다.
    # ANALYSIS는 요약 속 실적 키워드로 확정 사건 예외를 적용하지 않는다.
    if re.search(
        r"^how\b.{0,100}\b(?:earnings|results|revenue|profit)\b"
        r".{0,80}\b(?:impact|affect)\b.{0,80}\b(?:stock|shares|share price)\b",
        title,
    ):
        return "ANALYSIS"

    if has_contract_cancellation_context(title) or has_contract_cancellation_context(summary):
        return "CONTRACT_CANCELLATION_CONTEXT"

    if has_investment_cancellation_context(title) or has_investment_cancellation_context(summary):
        return "INVESTMENT_CANCELLATION_CONTEXT"

    # 제목 또는 요약의 미확정 거래를 후단의 단순 거래 키워드로 되살리지 않는다.
    if has_unconfirmed_transaction(title) or has_unconfirmed_transaction(summary):
        return "UNCONFIRMED_TRANSACTION"

    lifestyle_patterns = [
        r"먹는\s*법|데우는\s*법|요리\s*방법|요리\s*레시피",
        r"\bhow to (?:cook|reheat|wash|clean)\b",
        r"\b(?:hottest|favorite|popular)\b.*\bmovie genre\b",
    ]
    if any(re.search(pattern, title) for pattern in lifestyle_patterns):
        return "LIFESTYLE"

    # =====================================================
    # 1. 시장·주가 반응 기사
    # =====================================================

    market_reaction_patterns = [
        "[특징주]",
        "특징주]",
        "[종목",
        "급등",
        "급락",
        "상한가",
        "하한가",
        "stock surging",
        "stock plunging",
        "stock tumbling",
        "stock sliding",
        "stocks lower at close",
        "stocks higher at close",
    ]

    if contains_any(title, market_reaction_patterns):
        return "MARKET_REACTION"

    price_context = contains_any(
        title,
        [
            "주가",
            "주식",
            "stock",
            "shares",
            "share price",
        ]
    )

    percent_move = re.search(
        r"\d+(?:\.\d+)?\s*%[^가-힣A-Za-z0-9]{0,5}"
        r"(↑|↓|상승|하락|급등|급락)",
        title
    )

    english_move = re.search(r"\b(?:stocks?|shares)\s+(?:rises?|falls?|gains?|drops?|jumps?|slumps?)\b", title)
    if (price_context and percent_move) or english_move:
        return "MARKET_REACTION"
    # =====================================================
    # 2. 전망 / 기대 / 가능성 기사
    # 실제 기업 행동과 구별
    # =====================================================

    outlook_patterns = [
        "expected to",
        "likely to",
        "could",
        "might",
        "possibly",
        "potential",
        "전망",
        "예상",
        "가능성",
        "기대",
        "관측",
        "dow jones futures",
        "earnings preview",
        "달릴까",
        "오를까",
    ]

    if contains_any(earnings_context_without_benchmark(title), outlook_patterns):
        return "OUTLOOK"

    # =====================================================
    # 3. 비교 / 분석 기사
    # =====================================================

    analysis_patterns = [
        "comparing",
        "comparison",
        " vs. ",
        " vs ",
        "biggest risk",
        "risk facing",
        "is it a buy",
        "should you buy",
        "want to invest in",
        "how to invest in",
        "before its ipo",
        "what to do now",
        "valuation",
        "price target",
        "투자의견",
        "목표주가",
        "주간증시전망",
        "증시전망",
        "history says",
        "history suggests",
        "street calls of the week",
    ]

    if contains_any(title, analysis_patterns):
        return "ANALYSIS"

    # =====================================================
    # 4. 설명 / 해설 기사
    # =====================================================

    explainer_patterns = [
        "what it means",
        "here's why",
        "here’s why",
        "이유",
        "왜 ",
        "왜?",
        "의미",
        "필요성",
        "answer for why",
    ]

    if contains_any(title, explainer_patterns):
        return "EXPLAINER"

    return "EVENT_CANDIDATE"
def has_confirmed_event_inside_reaction(title, summary=""):
    """
    주가반응·전망·해설 기사라도 기사 내부에
    신규 확정 사건의 강한 근거가 있는지 확인한다.

    단순 '소식', '재평가', 과거 사건 언급은 살리지 않는다.
    """

    title = normalize_text(title)
    summary = normalize_text(summary)

    # 핵심:
    # 시장반응 제목 자체가 아니라 summary에서
    # 독립적인 확정 사건 근거를 우선 확인한다.
    evidence_text = summary

    if not evidence_text:
        return False

    # 단순 계약 단어 대신 실제 체결·결정 행동을 확인한다.
    action_patterns = [
        r"\b(?:signed|signs|executed|entered into|enters into)\b.{0,100}\b(?:contract|agreement)\b",
        r"\b(?:agrees? to acquire|agreed to acquire|completed acquisition|committed to invest)\b",
        r"\b(?:announces?|announced)\b.{0,80}\binvestment\b",
        r"\b(?:beat|beats|reported|reports)\b.{0,100}\b(?:estimates|revenue|earnings|results)\b",
        r"(?:공급\s*계약|본계약|계약).{0,30}(?:체결|확정)",
        r"(?:투자|증설|인수).{0,10}(?:결정|확정|완료)",
    ]
    for sentence in re.split(r"(?<=[.!?。])\s+|[\n;]", evidence_text):
        if (has_contract_cancellation_context(sentence)
                or has_investment_cancellation_context(sentence)):
            continue
        if has_unconfirmed_transaction(sentence):
            continue
        if re.search(r"last year|previously|지난해|작년|과거|memorandum of understanding|non.binding|\bmou\b", sentence):
            continue
        for pattern in action_patterns:
            for match in re.finditer(pattern, sentence):
                before = sentence[max(0, match.start() - 35):match.start()]
                after = sentence[match.end():match.end() + 12]
                if re.search(r"\bnot\b(?!\s+only\b)|\b(?:never|denied|denies|if|expected to|expects? to|plans? to|could|might|may)\b", before):
                    continue
                if re.search(r"\bno\s+(?:\w+\s+){0,3}(?:contract|agreement)\b", match.group()):
                    continue
                if re.search(r"\b(?:will|would)\s+(?:\w+\s+){0,2}$", before):
                    continue
                if re.search(r"예정|검토|미확정|가능성|하지 않|하지 않았|여부", after):
                    continue
                return True
    return False
def assess_event_evidence(article, event_info):
    """
    실제 사건 판정 이후
    그 사건을 뒷받침하는 근거의 강도를 평가한다.

    STRONG:
        계약 체결, 확정 수주, 투자 결정,
        공장 신설, 실제 실적 숫자,
        확정 M&A/정책 결정 등

    MEDIUM:
        실제 행동 가능성은 높지만
        표현이 상대적으로 약하거나 계획/약정 중심

    WEAK:
        사건 근거가 부족함
    """

    title = normalize_text(
        article.get("title", "")
    )

    summary = normalize_text(
        article.get("summary", "")
    )

    text = f"{title} {summary}".strip()

    event_type = event_info.get(
        "event_type",
        "NO_EVENT"
    )

    # 사건 자체가 아니면 근거도 없음
    if not event_info.get("is_real_event"):
        return {
            "evidence_strength": "WEAK",
            "evidence_reason": "실제 사건으로 확인되지 않음"
        }

    # =====================================================
    # CONTRACT
    # =====================================================

    if event_type == "CONTRACT":

        strong_contract = (
            contains_any(
                text,
                [
                    "signed contract",
                    "signs contract",
                    "won contract",
                    "wins contract",
                    "supply contract",
                    "supply agreement",
                    "entered into an agreement",
                    "enters into an agreement",
                    "공급계약",
                    "공급 계약",
                    "계약 체결",
                ]
            )
            or (
                "수주" in title
                and bool(
                    re.search(
                        r"\d[\d,.]*\s*"
                        r"(억|억원|조|조원|만원|원|척|대|개|건)",
                        title
                    )
                )
            )
        )

        if strong_contract:
            return {
                "evidence_strength": "STRONG",
                "evidence_reason": "계약 체결·확정 수주 근거 확인"
            }

        return {
            "evidence_strength": "MEDIUM",
            "evidence_reason": "계약 관련 행동은 확인되나 확정 근거 강도는 중간"
        }

    # =====================================================
    # CAPEX
    # =====================================================

    if event_type == "CAPEX":

        strong_capex = (
            contains_any(
                text,
                [
                    "announces investment",
                    "announced investment",
                    "commits",
                    "committed",
                    "new factory",
                    "new plant",
                    "공장 신설",
                    "공장 건설",
                    "투자 결정",
                    "투자 확정",
                    "설비투자",
                    "신규 구축",
                    "증설 결정",
                    "증설 착수",
                ]
            )
            or bool(
                re.search(
                    r"\d[\d,.]*\s*"
                    r"(억달러|만달러|달러|억원|억|조원|조)"
                    r".{0,30}"
                    r"(투자|신설|증설|구축)",
                    title
                )
            )
        )

        if strong_capex:
            return {
                "evidence_strength": "STRONG",
                "evidence_reason": "구체적 투자·시설 확정 근거 확인"
            }

        return {
            "evidence_strength": "MEDIUM",
            "evidence_reason": "투자 행동은 확인되나 확정 근거 강도는 중간"
        }

    # =====================================================
    # M&A
    # =====================================================

    if event_type == "M&A":

        strong_ma = contains_any(
            text,
            [
                "agrees to buy",
                "agreed to buy",
                "agrees to acquire",
                "agreed to acquire",
                "acquires",
                "acquired",
                "completed acquisition",
                "merger completed",
                "merger approved",
                "인수 완료",
                "인수 확정",
                "인수 계약",
                "합병 승인",
            ]
        )

        if strong_ma or has_signed_acquisition_agreement(title) or has_signed_acquisition_agreement(summary):
            return {
                "evidence_strength": "STRONG",
                "evidence_reason": "확정 인수·합병 근거 확인"
            }

        return {
            "evidence_strength": "MEDIUM",
            "evidence_reason": "M&A 행동은 확인됐으나 확정 표현 강도는 중간"
        }

    # =====================================================
    # EARNINGS
    # =====================================================

    if event_type == "EARNINGS":

        actual_number = bool(
            re.search(
                r"\d[\d,.]*\s*"
                r"(억|억원|조|조원|달러|%|퍼센트)",
                title
            )
        )

        actual_signal = contains_any(
            title,
            [
                "매출",
                "영업이익",
                "순이익",
                "흑자전환",
                "적자전환",
                "revenue",
                "profit",
                "earnings",
            ]
        )

        if actual_number and actual_signal:
            return {
                "evidence_strength": "STRONG",
                "evidence_reason": "실제 실적 수치·결과 확인"
            }

        return {
            "evidence_strength": "MEDIUM",
            "evidence_reason": "실적 변화는 확인됐으나 수치 근거는 제한적"
        }

    # =====================================================
    # 정책 / FOMC / 생산
    # =====================================================

    if event_type in [
        "FOMC",
        "POLICY",
        "PRODUCTION",
    ]:
        return {
            "evidence_strength": "STRONG",
            "evidence_reason": "확정 정책·생산 행동 확인"
        }

    # 사이버 침해사고·유출·보안 규제: 촉매 관측용이며 추천 문턱 미만으로 고정한다.
    if event_type == "INCIDENT":
        return {
            "evidence_strength": "MEDIUM",
            "evidence_reason": "침해사고·유출·보안규제 보도(촉매 관측용, 추천 문턱 미만)"
        }

    # 군사 공습·국방 R&D 협약·수주: 촉매 관측용이며 추천 문턱 미만으로 고정한다.
    if event_type == "GEOPOLITICAL":
        return {
            "evidence_strength": "MEDIUM",
            "evidence_reason": "군사 공습·정밀타격·미사일/드론 공격 보도(지정학 촉매 관측용, 추천 문턱 미만)"
        }

    if event_type == "DEFENSE_ORDER":
        return {
            "evidence_strength": "MEDIUM",
            "evidence_reason": "국방 R&D·전술통신망·자율전투체계 협약·수주 보도(촉매 관측용, 추천 문턱 미만)"
        }

    return {
        "evidence_strength": "MEDIUM",
        "evidence_reason": "실제 사건이나 근거 강도 추가 확인 필요"
    }
def understand_event(article):

    title = normalize_text(
        article.get("title", "")
    )

    summary = normalize_text(
        article.get("summary", "")
    )

    text = f"{title} {summary}".strip()

    # =====================================================
    # 기사 역할 판별
    #
    # 새로운 사건 발표가 아닌
    # 위험분석·투자분석·시장전망 기사는 사건에서 제외
    # =====================================================

    article_role = classify_article_role(
        title,
        summary
    )
    if os.getenv("ORION_DEBUG_EVENT_ROLE") == "1":
        key = (title, summary, article_role)
        if key not in _LOGGED_ARTICLE_ROLES:
            print("DEBUG ARTICLE ROLE:", title, "=>", article_role)
            _LOGGED_ARTICLE_ROLES.add(key)
    if article_role == 'CONTRACT_CANCELLATION_CONTEXT':
        return {
            'is_real_event': False,
            'event_type': 'NO_EVENT',
            'article_role': article_role,
            'reason': '계약 해제·해지·취소 문맥이며 신규 계약·수주 근거가 아님',
        }
    
    
    confirmed_event_override = (
        article_role in {"MARKET_REACTION", "OUTLOOK", "EXPLAINER"}
        and has_confirmed_event_inside_reaction(title, summary)
    )
    if article_role not in {"EVENT", "EVENT_CANDIDATE"}:

        # -------------------------------------------------
        # 주가반응·전망·해설 혼합 기사 예외
        #
        # 제목은 주가반응 기사라도 summary 안에서
        # 독립적인 신규 확정 사건이 확인되면
        # 아래 Event 판정 로직까지 통과시킨다.
        # -------------------------------------------------

        if (
            confirmed_event_override
        ):
            pass

        else:
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "article_role": article_role,
                "reason": f"{article_role} 성격의 기사이며 신규 확정 사건이 아님"
            }
    # =====================================================
    # 0. DART 원문 공시(단일판매ㆍ공급계약체결·영업(잠정)실적·신규시설투자등)
    #
    #    공시 원문 자체가 확정 사건 근거다. source='DART'이고 공시명이
    #    엄선 3대 공시로 분류될 때만 인정하며, 일반 기사 규칙으로 확대하지 않는다.
    # =====================================================

    dart_event_type = dart_disclosure_event_type(article)
    if dart_event_type:
        return {
            "is_real_event": True,
            "event_type": dart_event_type,
            "article_role": article_role,
            "reason": DART_EVENT_REASONS[dart_event_type],
        }
    # =====================================================
    # 1. 명백한 비사건 콘텐츠
    # 가장 먼저 제거한다.
    # =====================================================

    no_event_patterns = [

        # 매수/추천
        "stocks to watch",
        "stocks to buy",
        "stock to buy",
        "better buy",
        "best stocks",
        "top stock",
        "stock pick",
        "should you buy",
        "worth buying",
        "we love",
        "investors are missing",

        # 투자 조언
        "urges investors",
        "for investors",
        "what investors need to know",
        "spread bets",
        "to consider",

        # 단순 주가 기사
        "why is",
        "why shares",
        "stock surging",
        "stock plunging",
        "stock tumbling",
        "stock sliding",
        "here's why",
        "here’s why",

        # 시장 프리뷰
        "dow jones futures",
        "data due",
        "set to report earnings",
        "earnings preview",

        # 밸류에이션/해설
        "forward earnings",
        "price target",
        "valuation",
        "times earnings",

        # 한국어
        "추천주",
        "주목할 종목",
        "매수 추천",
        "목표가",
        "투자 포인트",
        "살까",
        "사야 할까",
    ]

    
    if contains_any(text, no_event_patterns):

        if not confirmed_event_override:
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "reason": "투자권유·해설·시장반응 콘텐츠"
            }
        

    # =========================================================
    # FOMC / FED 정책 이벤트
    # 반드시 미국 연준이 주체여야 함
    # =========================================================

    # -----------------------------------------------------
    # 한국어 미국 기준금리 실제 결정
    #
    # 예:
    # 美, 기준금리 0.25%p 인상
    # 미국, 기준금리 0.25%p 인하
    #
    # 전망·기대·우려는 여기서 잡지 않는다.
    # -----------------------------------------------------

    korean_us_rate_decision = (
        contains_any(
            title,
            [
                "美, 기준금리",
                "美 기준금리",
                "미국, 기준금리",
                "미국 기준금리",
                "미 연준, 기준금리",
                "연준, 기준금리",
            ]
        )
        and contains_any(
            title,
            [
                "인상",
                "인하",
                "동결",
            ]
        )
        and not contains_any(
            title,
            [
                "전망",
                "예상",
                "기대",
                "우려",
                "가능성",
                "관측",
                "검토",
                "인상 기대",
                "인하 기대",
            ]
        )
    )

    if korean_us_rate_decision and has_direct_us_rate_decision_title(title):
        return {
            "is_real_event": True,
            "event_type": "FOMC",
            "reason": "미국 기준금리 실제 결정 확인"
        }
    # 제목의 직접 결정이 없으면 FOMC 경로만 건너뛴다.
    # 요약에 연준 배경이 있어도 제목의 별도 기업 계약·투자 사건은 계속 판정한다.
    if has_direct_us_rate_decision_title(title):
        # -------------------------------------------------
        # FOMC 후속 시장반응 기사 제외
        #
        # 실제 Fed 결정 자체가 아니라
        # 그 결정 이후 주식·환율·채권시장의 반응을 다룬 기사
        # -------------------------------------------------

        fed_market_reaction = contains_any(
            title,
            [
                "코스피",
                "코스닥",
                "나스닥",
                "다우",
                "s&p 500",
                "증시",
                "주가",
                "환율",
                "원·달러",
                "원달러",
                "미국채",
                "국채금리",
                "채권금리",
            ]
        )

        if fed_market_reaction:
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "reason": "미국 금리 결정 이후 시장반응 기사이며 FOMC 원사건이 아님"
            }
    

        fed_uncertain_context = contains_any(
            text,
            [
                "expected to",
                "expectation",
                "expectations",
                "hope that",
                "hopes that",
                "renewed hope",
                "likely to",
                "unlikely to",
                "could",
                "might",
                "may ",
                "won't be as eager",
                "would raise",
                "would cut",
                "rate hike bets",
                "rate cut bets",
                "bets on",
                "금리 인상 우려",
                "금리 인하 기대",
                "금리 인상 가능성",
                "금리 인하 가능성",
                "금리 인상 전망",
                "금리 인하 전망",
                "연내 금리 인상",
                "연내 금리 인하",
                "금리 인상 한 번 더",
                "금리 인하 한 번 더",
                "인상 근거 놓고",
                "인하 근거 놓고",
            ]
        )

        if has_speculative_context(text) or fed_uncertain_context:
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "reason": "미국 금리 전망·가능성이며 실제 정책 결정이 아님"
            }

        return {
            "is_real_event": True,
            "event_type": "FOMC",
            "reason": "실제 미국 통화정책·금리 결정"
        }
    # =====================================================
    # PRICE_CHANGE
    # 실제 제품·서비스 가격의 확정 인상/인하
    #
    # 예:
    # GPU 렌탈가를 최대 21% 인상하기로 결정
    # 제품 가격을 10% 인하한다고 발표
    #
    # 주가 상승/하락, 목표가, 가격 전망은 제외
    # =====================================================

    price_target_patterns = [
        "가격",
        "판매가",
        "렌탈가",
        "이용료",
        "요금",
        "구독료",
        "단가",
        "price",
        "pricing",
        "rental price",
        "subscription price",
        "fee",
    ]

    price_change_patterns = [
        "가격 인상",
        "가격 인하",
        "판매가 인상",
        "판매가 인하",
        "렌탈가 인상",
        "렌탈가 인하",
        "이용료 인상",
        "이용료 인하",
        "요금 인상",
        "요금 인하",
        "구독료 인상",
        "구독료 인하",
        "단가 인상",
        "단가 인하",
        "raise prices",
        "raises prices",
        "raised prices",
        "price increase",
        "price increases",
        "increase prices",
        "increases prices",
        "cut prices",
        "cuts prices",
        "price cut",
        "price reduction",
        "lower prices",
    ]

    price_confirmed_patterns = [
        "결정",
        "결정했다",
        "결정해",
        "발표",
        "발표했다",
        "시행",
        "적용",
        "부터",
        "하기로",
        "will raise",
        "will increase",
        "will cut",
        "announced",
        "effective",
    ]

    price_speculative_patterns = [
        "전망",
        "예상",
        "기대",
        "가능성",
        "관측",
        "검토",
        "우려",
        "오를 것",
        "내릴 것",
        "상승 전망",
        "하락 전망",
        "could",
        "might",
        "may raise",
        "may increase",
        "may cut",
        "expected to",
        "likely to",
    ]

    # 주식 자체의 가격 변동은 PRICE_CHANGE가 아니다.
    stock_price_context = contains_any(
        text,
        [
            "주가",
            "목표주가",
            "목표가",
            "stock price",
            "share price",
            "shares rose",
            "shares fell",
        ]
    )

    structured_price_change = bool(
        re.search(
            r"(가격|판매가|렌탈가|이용료|요금|구독료|단가)"
            r".{0,30}"
            r"(인상|인하)",
            text
        )
    )
    confirmed_price_change = (
        contains_any(text, price_target_patterns)
        and (
            contains_any(text, price_change_patterns)
            or structured_price_change
        )
        and contains_any(text, price_confirmed_patterns)
        and not contains_any(text, price_speculative_patterns)
        and not stock_price_context
    )

    if confirmed_price_change:
        return {
            "is_real_event": True,
            "event_type": "PRICE_CHANGE",
            "reason": "제품·서비스의 실제 가격 변경 결정 확인"
        }
    # =====================================================
    # 3. POLICY / 관세 / 수출규제 / 제재
    # =====================================================

    policy_patterns = [
        "imposes tariff",
        "impose tariff",
        "announces tariff",
        "raises tariff",
        "tariff on",
        "export restrictions",
        "export restriction",
        "export ban",
        "imposes sanctions",
        "announces sanctions",

        "관세 부과",
        "관세 인상",
        "수출 규제",
        "수출 제한",
        "수출 금지",
        "제재 발표",
    ]
    if contains_any(title, policy_patterns) and has_direct_policy_action_title(title):
        policy_uncertain = contains_any(

            text,

            [

                "검토 중",

                "검토중",

                "방안 검토",

                "부과 검토",

                "도입 검토",

                "considering",

                "under consideration",

                "may impose",

                "could impose",

                "might impose",

            ]

        )

        if policy_uncertain:

            return {

                "is_real_event": False,

                "event_type": "NO_EVENT",

                "reason": "정책 검토 단계이며 실제 확정 정책이 아님"

            }


        # "관세 부과 시", "부과할 경우" 등은
        # 실제 정책 시행이 아니라 가정이다.
        hypothetical_policy = contains_any(
            title,
            [
                "관세 부과 시",
                "관세 부과할 경우",
                "관세를 부과할 경우",
                "tariff if",
                "if tariff",
            ]
        )

        if hypothetical_policy:
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "reason": "가정형 정책 기사이며 실제 정책 결정이 아님"
            }

        return {
            "is_real_event": True,
            "event_type": "POLICY",
            "reason": "실제 정부 정책·관세·수출규제 변화"
        } 

        
    # =====================================================
    # 2. M&A
    #
    # 핵심:
    # '인수'라는 단어가 있다는 것과
    # 실제 인수가 확정됐다는 것은 다르다.
    # =====================================================

    def ma_event(reason):
        if is_unlinked_foreign_domestic_ma(title, summary):
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "article_role": article_role,
                "reason": "국내 상장사 연결이 없는 해외 내수 M&A",
            }
        return {"is_real_event": True, "event_type": "M&A", "reason": reason}

    ma_confirmed_en = [
        "agrees to buy",
        "agreed to buy",
        "agrees to acquire",
        "agreed to acquire",
        "acquires",
        "acquired",
        "completes acquisition",
        "completed acquisition",
        "merger completed",
        "merger approved",
        "enters into an agreement to acquire",
        "entered into an agreement to acquire",
    ]

    if has_signed_acquisition_agreement(title) or has_signed_acquisition_agreement(summary):
        return ma_event("기업 인수·합병 거래 계약 체결 확인(거래 종결은 별도)")

    if contains_any(text, ma_confirmed_en):
        return ma_event("실제 인수·합병 사건")

    # -----------------------------------------------------
    # 한국어 M&A
    #
    # "인수"라는 단어만으로 확정 M&A로 판정하지 않는다.
    #
    # 확정:
    #   A사, B사 인수
    #   A사, B사 인수 계약 체결
    #   A사, B사 인수 완료
    #
    # 미확정:
    #   인수 검토 / 추진 / 협상 / 본격화
    #   기업결합 심사 / 사전심사
    # -----------------------------------------------------

    korean_ma_uncertain = contains_any(
        title,
        [
            "인수 검토",
            "인수 추진 검토",
            "인수 추진",
            "인수 본격화",
            "인수설",
            "인수 가능성",
            "인수 협상",
            "인수 논의",
            "인수 타진",
            "인수 제안",

            "합병 검토",
            "합병 추진",
            "합병 가능성",
            "합병 논의",

            "기업결합 사전심사",
            "기업결합 심사",
            "사전심사 개시",

            "동시 검토",

            "인수인 이유",
            "인수 이유",
            "인수해야",
            "인수 필요",
            "인수가 필요한",
            "합병 이유",
        ]
    )

    korean_ma_explainer = contains_any(
        title,
        [
            "이유",
            "왜 ",
            "왜?",
            "필요성",
            "의미",
            "최종관문",
        ]
    )

    # 확정성이 명시된 한국어 M&A
    korean_ma_confirmed = contains_any(
        title,
        [
            "인수 완료",
            "인수 확정",
            "인수 계약",
            "인수 계약 체결",
            "인수하기로",
            "인수키로",

            "합병 완료",
            "합병 확정",
            "합병 승인",
            "합병 계약",
            "합병하기로",
            "합병키로",
        ]
    )
    # 인수·매각 + 실제 거래계약 체결
    korean_ma_transaction_signed = bool(
        re.search(
            r"(인수|매각|합병)"
            r".{0,40}"
            r"(spa\s*체결|주식매매계약\s*체결|본계약\s*체결|매각\s*계약\s*체결)",
            title
        )
    )

    if (
        korean_ma_transaction_signed
        and not korean_ma_explainer
    ):
        return ma_event("인수·매각 관련 실제 거래계약 체결 확인")

    if (
        korean_ma_confirmed
        and not korean_ma_uncertain
        and not korean_ma_explainer
    ):
        return ma_event("확정된 한국어 인수·합병 행동 확인")

    # -----------------------------------------------------
    # 짧고 직접적인 확정형 제목
    #
    # 예:
    # "엔비디아, 허깅페이스 인수"
    #
    # 단, 추진/검토/협상/심사 등의 문맥은 위에서 차단
    # -----------------------------------------------------

    korean_direct_ma = bool(
        re.search(
            r"^[^…]{1,60}[,\s]+[^…]{1,60}\s+(인수|합병)"
            r"(?:\s*$|…(?:개장전|장중|시간외)?[↑↓]?\s*$)",
            title
        )
    )

    if (
        korean_direct_ma
        and not korean_ma_uncertain
        and not korean_ma_explainer
    ):
        return ma_event("제목에서 직접 확인된 확정 인수·합병")

    # =====================================================
    # 3. 계약 / 수주 / 공급
    # =====================================================

    if is_executive_employment_agreement_context(title, summary):
        return {
            "is_real_event": False,
            "event_type": "NO_EVENT",
            "article_role": article_role,
            "reason": "임원 근로·보상 계약 문맥이며 상업 수주·공급 계약이 아님",
        }

    contract_patterns = [
        "wins contract",
        "won contract",
        "signed contract",
        "signs contract",
        "supply contract",
        "supply agreement",
        "purchase order",
        
        

        "공급계약",
        "공급 계약",
        "계약 체결",
        
    ]

    # 계약 판정은 제목을 우선하고, 요약은 금액·상대방·체결 동사가 같은 문장에
    # 모두 있을 때만 근거로 인정한다(요약 한 구절로 계약을 만들지 않는다).
    contract_summary_evidence = summary_contract_evidence(summary)
    contract_title_uncertain = contract_uncertain_near(title, contract_patterns)
    # '지난해 공급계약을 맺은' 같은 과거 계약을 현재 사건으로 올리지 않는다.
    contract_title_past = bool(SUMMARY_PAST.search(title))

    if (contains_any(title, contract_patterns) or contract_summary_evidence) \
            and not contract_title_uncertain \
            and not contract_title_past:
        return {
            "is_real_event": True,
            "event_type": "CONTRACT",
            "reason": "실제 계약·수주·공급 변화"
        }

    # 영어: 실제 계약 체결 문장(문장 단위, 미확정·과거·해지 문장 제외)
    confirmed_agreement = sentence_confirms(
        text,
        r"\b(signed|signs|entered into|enters into)\b"
        r".{0,60}"
        r"\b(agreement|deal)\b",
    )

    if confirmed_agreement:
        return {
            "is_real_event": True,
            "event_type": "CONTRACT",
            "reason": "실제 계약 체결 문장 확인"
            
        }
    # -----------------------------------------------------
    # 영어: 확정 계약 + 실제 공급/서비스 이행
    #
    # 예:
    # definitive agreements to serve a Google data center
    #
    # 단순 agreement 언급은 인정하지 않는다.
    # -----------------------------------------------------

    definitive_service_agreement = sentence_confirms(
        text,
        r"\bdefinitive agreements?\b"
        r".{0,40}"
        r"\bto\s+(serve|supply|provide|deliver)\b",
    )

    if definitive_service_agreement:
        return {
            "is_real_event": True,
            "event_type": "CONTRACT",
            "reason": "확정 계약과 실제 공급·서비스 이행 확인"
        }
    # -----------------------------------------------------
    # 영어: 구체적 금액이 확인된 실제 수주잔고
    #
    # 예:
    # Super Micro reports $60 billion order backlog
    #
    # 단순 order backlog / orderbook 언급은 통과시키지 않는다.
    # -----------------------------------------------------

    confirmed_order_backlog = sentence_confirms(
        text,
        r"(?:reports?|reported|posts?|posted|records?|recorded)"
        r".{0,60}"
        r"\$[\d,.]+\s*"
        r"(?:million|billion|trillion)?"
        r".{0,40}"
        r"(?:order backlog|orderbook)",
    )

    if confirmed_order_backlog:
        return {
            "is_real_event": True,
            "event_type": "CONTRACT",
            "reason": "구체적 금액이 확인된 실제 수주잔고 발표"
        }
    # -----------------------------------------------------
    # 한국어 신규 수주
    #
    # 숫자 + '수주'만으로는 부족하다.
    # 과거 수주 조사/비리/평가 문맥은 신규 사건이 아니다.
    # -----------------------------------------------------
    # -----------------------------------------------------
    # 한국어 신규 수주
    #
    # 핵심 원칙:
    # 단순히 제목에 "수주"라는 단어가 있다고
    # 신규 CONTRACT로 판정하지 않는다.
    #
    # 1. "수주잔고 / 수주전망 / 수주 기대" 등은 제외
    # 2. 영업이익·매출 등의 숫자를 수주금액으로 오인하지 않는다.
    # 3. 실제 신규 수주 행동이 제목에서 확인돼야 한다.
    # -----------------------------------------------------

    korean_order_context_only = contains_any(
        title,
        [
            "수주 과정",
            "수주 과정 조사",
            "수주 비리",
            "수주 의혹",
            "수주 관련 조사",
            "유리한 평가",

            "수주잔고",
            "수주 잔고",
            "수주 전망",
            "수주 기대",
            "수주 예상",
            "수주 목표",
            "수주 증가",
            "수주 확대",
            "수주 가속화",
        ]
    )

    korean_order_secondary = contains_any(
        title,
        [
            "주가",
            "급등",
            "급락",
            "상승",
            "하락",
            "반등",
            "이유는",
            "왜",
            "목표가",
            "전망",
            "예상",
            "기대",
            "목표",
            "건설주",
            "관련주",
            "사이클",
        ]
    )

    # -----------------------------------------------------
    # 수량 + 수주
    #
    # 예:
    # "컨테이너선 2척 4445억원 수주"
    # "탱커 6척 수주"
    # -----------------------------------------------------

    korean_order_quantity = bool(
        re.search(
            r"\d[\d,.]*\s*(척|대|개|건|종)"
            r".{0,40}"
            r"수주",
            title
        )
    )

    # -----------------------------------------------------
    # 금액이 실제로 '수주'와 연결되어 있는 경우만 인정
    #
    # 예:
    # "535억 규모 ... 공급계약"
    # "104.6억 수주"
    #
    # 영업이익 1조처럼 수주와 무관한 숫자는 제외
    # -----------------------------------------------------

    korean_order_amount = bool(
        re.search(
            r"\d[\d,.]*\s*"
            r"(억원|억|조원|조)"
            r"\s*(규모\s*)?"
            r".{0,25}"
            r"수주",
            title
        )
    )

    # -----------------------------------------------------
    # 기업이 사업/프로젝트를 직접 수주했다고
    # 제목에서 명시하는 형태
    #
    # 예:
    # 웨이버스 "...구축 사업 수주"
    # -----------------------------------------------------

    korean_direct_order = bool(
        re.search(
            r"(사업|공사|프로젝트|장비|선박|시스템)"
            r".{0,30}"
            r"수주(?:$|[\s\"'…·,])",
            title
        )
    )
    # -----------------------------------------------------
    # 계약이라는 단어가 생략된 '확정 공급' 제목
    #
    # 예:
    # 포스코퓨처엠, 삼성SDI에 양극재 6조 공급
    # LG전자, 르노 첫 상용 SDV에 '통합 콕핏' 공급
    #
    # 공급 전망 / 공급 가능성 / 공급 부족 등은 제외
    # -----------------------------------------------------

    # 금액 근거가 있는 '에 … 공급'만 인정한다. '대출 공급', '가스 공급 협력',
    # '주식 공급 과잉' 같은 일반 명사 문장은 계약이 아니다.
    korean_supply_noncontract = any(re.search(pattern, title) for pattern in (
        r"(?:대출|자금|물량|주식|채권|예금|유동성|지원|과잉|공급망|수급|시장)\s*공급",
        r"공급\s*(?:과잉|협력|추진|전망|부족|차질|중단|다변화|수급|우려|계획|예정|검토|가능성|협의)",
    ))
    korean_direct_supply = bool(
        not korean_supply_noncontract
        and re.search(
            r".{1,80}"
            r"(에|에게)\s*"
            r".{1,60}"
            r"공급(?:$|[\s\"'…·,])",
            title
        )
    )

    korean_supply_uncertain = contains_any(
        title,
        [
            "공급 전망",
            "공급 예상",
            "공급 기대",
            "공급 가능성",
            "공급 검토",
            "공급 계획",
            "공급 예정",
            "공급 부족",
            "공급 우려",
            "공급 확대 전망",
            "공급 증가 전망",
        ]
    )

    if (
        (
            korean_order_quantity
            or korean_order_amount
            or korean_direct_order
            or korean_direct_supply
        )
        and not korean_order_context_only
        and not korean_order_secondary
        and not korean_supply_uncertain
    ):
        return {
            "is_real_event": True,
            "event_type": "CONTRACT",
            "reason": "제목에서 실제 신규 수주 행동 확인"
        }

    # =====================================================
    # 4. CAPEX / 투자 / 증설
    # =====================================================

    # 비상장 스타트업·벤처의 투자 유치·펀딩 라운드는 상장사 설비투자(CAPEX)가 아니다.
    if is_funding_round_context(title):
        return {
            "is_real_event": False,
            "event_type": "NO_EVENT",
            "reason": "투자 유치·펀딩 라운드 문맥이며 상장사 설비투자(CAPEX)가 아님"
        }

    capex_patterns = [
        "to invest",
        "will invest",
        "plans to invest",
        "announces investment",
        "announced investment",
        
        "invest $",
        "invests $",
        
        "spending plan",
        "raises spending",
        "boosts spending",
        "new factory",
        "new plant",
        "expand production",
        "expands production",
        
        "투자 계획",
        "설비투자",
        "설비투자",
        "시설투자",
        "신공장",
        "증설한다",
        "증설하기로",
        "증설 결정",
        "증설 착수",
        "증설 완료",
        "증설 투자",

        "공장 건설",
        "생산능력 확대",
    ]

    # 요약의 사업 소개·자금 사용 계획만으로 제목을 CAPEX로 승격하지 않는다.
    # 기존 주가반응 혼합 기사 예외는 요약에 실제 투자 발표가 있을 때만 유지한다.
    capex_text = title
    if confirmed_event_override:
        for sentence in re.split(r"(?<=[.!?。])\s+|[\n;]", summary):
            if re.search(
                r"\b(?:announces?|announced|committed to invest)\b.{0,80}"
                r"\b(?:investment|invest)\b|(?:투자|증설).{0,10}(?:결정|확정|완료)",
                sentence,
            ) and has_confirmed_event_inside_reaction(title, sentence):
                capex_text += f" {sentence}"

    if contains_any(capex_text, capex_patterns):

        # 향후 투자·증설 전망·인터뷰·경고는 실제 신규 CAPEX 사건이 아니다.
        if has_speculative_context(capex_text) or is_capex_commentary_context(capex_text):
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "reason": "투자·증설 전망·인터뷰 문맥이며 실제 확정 CAPEX가 아님"
            }

        return {
            "is_real_event": True,
            "event_type": "CAPEX",
            "reason": "실제 투자·CAPEX·생산능력 변화"
        }
    # 한국어: 구체적인 금액이 있는 실제 투자
    # -----------------------------------------------------
    # 한국어: 실제 물리적 설비 / 공장 / 생산시설 신규 구축
    # -----------------------------------------------------

    korean_facility_build = re.search(
        r"(발전설비|생산설비|제조설비|설비|생산라인|공장|생산시설)"
        r".{0,25}"
        r"(신규\s*구축|신설|설치|착공|짓는다|건설한다)",
        title
    )

    korean_facility_uncertain = contains_any(
        title,
        [
            "구축 계획",
            "신설 계획",
            "설치 계획",
            "착공 계획",
            "구축 예정",
            "신설 예정",
            "검토 중",
            "검토중",
            "가능성",
            "전망",
        ]
    )

    if korean_facility_build and not korean_facility_uncertain:
        return {
            "is_real_event": True,
            "event_type": "CAPEX",
            "reason": "실제 설비·생산시설 신규 구축 확인"
        }
    # =========================================================

    # PRODUCTION / 실제 생산·가동 변화

    # =========================================================

    # 한국어: 실제 공장·생산시설 가동률 확인

    korean_operation_rate = (

        re.search(

            r"(공장|생산라인|생산시설|라인)"

            r".{0,30}"

            r"\d+(?:\.\d+)?\s*%\s*가동",

            title

        )

        or re.search(

            r"\d+(?:\.\d+)?\s*%\s*가동"

            r".{0,30}"

            r"(공장|생산라인|생산시설|라인)",

            title

        )

    )

    if korean_operation_rate:

        return {

            "is_real_event": True,

            "event_type": "PRODUCTION",

            "reason": "실제 공장·생산시설 가동률 변화 확인"

        }
    
    
    korean_investment_amount = re.search(
        r"\d[\d,.]*\s*"
        r"(억달러|만달러|달러|억원|억|조원|조)"
        r"\s*"
        r"(규모\s*)?"
        r"(투자(?:$|[\s…·,:])|투자한다|투자하기로|투자 결정|투자 확정)",
        title
    )
    if (
        korean_investment_amount
        and not has_speculative_context(title)
    ):
        return {
            "is_real_event": True,
            "event_type": "CAPEX",
            "reason": "구체적 투자 금액과 확정 투자 행동 확인"
        }
    # "announces $50 billion investment in ..." 같은
    # 실제 투자 발표 문장 처리

    if re.search(
        r"\b(announces|announced|plans|planned|commits|committed)\b"
        r".{0,40}"
        r"\binvestment\b",
        capex_text
    ):

        if has_speculative_context(capex_text) or is_capex_commentary_context(capex_text):
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "reason": "투자 전망·인터뷰 문맥이며 실제 확정 CAPEX가 아님"
            }

        return {
            "is_real_event": True,
            "event_type": "CAPEX",
            "reason": "실제 투자·CAPEX·생산능력 변화"
        }

    # =====================================================
    # 5. 실적 / 가이던스
    # =====================================================

    earnings_patterns = [
        
        # 영어 실제 실적
        "reports revenue",
        "reported revenue",
        "revenue doubles",
        "revenue rose",
        "revenue rises",
        "revenue increased",
        "profit surge",
        "profit rises",
        "earnings beat",
        "earnings miss",
        "quarterly profit",
        "quarterly revenue",
        "raises guidance",
        "raised guidance",
        "cuts guidance",
        "cut guidance",
        "forecasts annual revenue",
        "revenue above estimates",
        "record revenue",

        # 한국어 - 행동 자체가 명확한 경우
        "흑자전환",
        "흑자 전환",
        "적자전환",
        "적자 전환",
        "가이던스 상향",
        "가이던스 하향",
    ]

    
    if contains_any(text, earnings_patterns):

        # -------------------------------------------------
        # 실적 분석·비교·전망은 실제 신규 실적 발표가 아니다.
        # -------------------------------------------------

        earnings_secondary = contains_any(
            earnings_context_without_benchmark(title),
            [
                # 영어 비교·분석
                "comparing",
                "comparison",
                " vs. ",
                " vs ",
                "trajectory",
                "trajectories",

                # 영어 미래 전망
                "expected to",
                "expects to",
                
    

                # 한국어 전망·기대
                "전망",
                "예상",
                "기대",
                "추정",
            ]
        )

        if earnings_secondary:
            return {
                "is_real_event": False,
                "event_type": "NO_EVENT",
                "reason": "실적 비교·분석·전망이며 신규 확정 실적이 아님"
            }

        return {
            "is_real_event": True,
            "event_type": "EARNINGS",
            "reason": "실제 실적·가이던스 변화"
        }
        
    # 영어: 분기 실적 결과 + 예상치 상회 / 가이던스 상향
    english_earnings_result = (
        re.search(
            r"\bq[1-4]\s+\d{4}\s+earnings\b",
            title
        )
        and (
            re.search(
                r"\b(beat|beats|beat expectations|"
                r"smashed|topped|exceeded)\b"
                r".{0,50}"
                r"\b(expectations|estimates)\b",
                text
            )
            or re.search(
                r"\b(raise|raises|raised|raising)\b"
                r".{0,60}"
                r"\b(revenue|guidance|forecast|outlook|expectations)\b",
                text
            )
        )
    )

    if english_earnings_result:
        return {
            "is_real_event": True,
            "event_type": "EARNINGS",
            "reason": "분기 실적 결과와 예상치·가이던스 변화 확인"
        }
    # 영어: 분기 실적 기사 + 실제 결과 신호
    #
    # Q4 Earnings Call Highlights
    # Fiscal Q3 Results
    # 같은 형식의 실제 실적 기사 처리
    english_period_report = (
        re.search(
            r"\b(?:fiscal\s+)?q[1-4]\s+\d{4}\b"
            r".{0,40}"
            r"\b(earnings|results|earnings call)\b",
            title
        )
        or re.search(
            r"\b(earnings call highlights|fiscal q[1-4] results)\b",
            title
        )
        or (re.search(r"\breports?\b|\breported\b", title)
            and not re.search(r"\b(?:will|to|scheduled to)\s+report\b", title)
            and re.search(r"\bfiscal\s+(?:first|second|third|fourth)[ -]quarter\b"
                          r".{0,60}\b(?:results|earnings)\b", title))
    )

    english_actual_result_signal = (
        re.search(
            r"\b(better-than-expected|beat|beats|beating|"
            r"record|surpasses|surpassed|exceeds|exceeded)\b",
            text
        )
        or re.search(
            r"\b(raise|raises|raised|raising|guide|guides|guiding)\b"
            r".{0,60}"
            r"\b(guidance|revenue|profit|earnings|growth|outlook)\b",
            text
        )
    )

    if english_period_report and english_actual_result_signal:
        return {
            "is_real_event": True,
            "event_type": "EARNINGS",
            "reason": "분기 실적 기사에서 실제 결과·가이던스 변화 확인"
        }

    # -----------------------------------------------------
    # 한국어 실제 실적
    #
    # 실적은 반드시 '금액'이 있어야 하는 것이 아니다.
    # 기간 + 실적지표 + 확정된 결과 변화도 실제 실적이다.
    # -----------------------------------------------------

    korean_period = contains_any(
        title,
        [
            "1분기",
            "2분기",
            "3분기",
            "4분기",
            "상반기",
            
            "연간",
        ]
    )
    korean_monthly_period = bool(
        re.search(
            r"\b(?:1[0-2]|[1-9])월\b",
            title
        )
    )
    korean_metric = contains_any(
        title,
        [
            "매출",
            "영업이익",
            "순이익",
            "순익",
            "실적",
        ]
    )

    korean_result_change = contains_any(
        title,
        [
            "급증",
            "급감",
            "증가",
            "감소",
            "늘어",
            "줄어",
            "사상 최대",
            "사상 첫",
            "최대 실적",
            "최대 매출",
            "흑자전환",
            "흑자 전환",
            "적자전환",
            "적자 전환",
        ]
    )

    korean_result_number = bool(
        re.search(
            r"(매출(?:액)?|영업이익|순이익|순익)"
            r".{0,25}?"
            r"\d[\d,.]*\s*(억|억원|조|조원|만원|원)",
            title
        )
    )

    korean_result_percent = bool(
        re.search(
            r"(매출(?:액)?|영업이익|순이익|순익)"
            r".{0,25}?"
            r"\d[\d,.]*\s*%",
            title
        )
    )
    korean_earnings_speculative = contains_any(
        earnings_context_without_benchmark(title),
        [
            "전망",
            "예상",
            "기대",
            "추정",
            "넘을듯",
            "넘을 듯",
            "예상된다",
            "전망된다",
            "것으로 보인다",
            "것으로 예상",
            "것으로 전망",
        ]
    )

    if (
        (korean_period or korean_monthly_period)
        and korean_metric
        and not korean_earnings_speculative
        and (
            korean_result_change
            or korean_result_number
            or korean_result_percent
        )
    ):
        return {
            "is_real_event": True,
            "event_type": "EARNINGS",
            "reason": "실적 기간과 확정된 실적 변화 확인"
        }


    # =====================================================
    # 6. 생산 / 양산
    # =====================================================

    production_patterns = [
        "mass production",
        "begins production",
        "began production",
        "commercial production",
        "starts production",
        "양산 시작",
        "양산 본격화",
        "상업 생산",
    ]

    if contains_any(text, production_patterns):

        return {
            "is_real_event": True,
            "event_type": "PRODUCTION",
            "reason": "실제 생산·양산 변화"
        }

    # =====================================================
    # 고객사 품질테스트 통과 / 제품 승인
    # =====================================================

    customer_quality_approval = (
        contains_any(title, [
            "품질테스트 통과",
            "품질 테스트 통과",
            "고객사 품질검증 통과",
            "고객사 품질 검증 통과",
        ])
        and not has_speculative_context(title)
    )

    if customer_quality_approval:
        return {
            "is_real_event": True,
            "event_type": "APPROVAL",
            "reason": "고객사 품질테스트 통과 확인"
        }


    # =====================================================
    # 7. 사이버 침해사고·정보 유출·보안 규제 → INCIDENT
    #
    # 추천 문턱(70) 미만(60점) 촉매로만 인정한다. 단독 추천·속보로는 나가지 않는다.
    # 가장 뒤에 판정해 계약·실적·투자 같은 직접 사건이 있으면 그 유형을 우선한다.
    # =====================================================

    if detect_cyber_incident(title, summary):
        return {
            "is_real_event": True,
            "event_type": "INCIDENT",
            "article_role": article_role,
            "reason": "사이버 침해사고·정보 유출·보안 규제 사건(추천 문턱 미만 촉매)"
        }

    # =====================================================
    # 8. 군사 공습·정밀타격·미사일/드론 공격 → GEOPOLITICAL
    # 9. 국방 R&D·전술통신망·자율전투체계 협약·수주 → DEFENSE_ORDER
    #
    # INCIDENT와 같이 추천 문턱(70) 미만 60점 관측 촉매로만 인정한다.
    # =====================================================

    if detect_geopolitical_strike(title, summary):
        return {
            "is_real_event": True,
            "event_type": "GEOPOLITICAL",
            "article_role": article_role,
            "reason": "군사 공습·정밀타격·미사일/드론 공격(지정학 촉매 관측용, 추천 문턱 미만)"
        }

    if detect_defense_order(title, summary):
        return {
            "is_real_event": True,
            "event_type": "DEFENSE_ORDER",
            "article_role": article_role,
            "reason": "국방 R&D·전술통신망·자율전투체계 협약·수주(촉매 관측용, 추천 문턱 미만)"
        }

    # =====================================================
    # 10. 어느 조건에도 해당하지 않으면 사건으로 만들지 않는다.
    # =====================================================

    return {
        "is_real_event": False,
        "event_type": "NO_EVENT",
        "article_role": article_role,
        "reason": "확인 가능한 실제 행동·변화 없음"
}
