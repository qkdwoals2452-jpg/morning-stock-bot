"""Exact press aliases and explicit coordinated subjects, without fuzzy matching."""
import re

COMPANY_ALIASES = {
    '현대자동차': ('현대차',),
    '삼성중공업': ('삼성重', '삼성중'),
    '한화에어로스페이스': ('한화에어로',),
    '한국항공우주': ('KAI',),
    '하나금융지주': ('하나금융',),
    '우리금융지주': ('우리금융',),
}
# 영문 언론 표기 → KRX 공식 종목명. data/krx_stocks.json에 실제 존재하는
# 종목명·종목코드와 100% 일치하는 항목만 수록한다(test_event_noise_phase2.py 검증).
EN_COMPANY_ALIASES = {
    'SK하이닉스': ('SK Hynix',),
    '삼성전자': ('Samsung Electronics',),
    '삼성물산': ('Samsung C&T', 'Samsung C&T Corporation'),
    '한화시스템': ('Hanwha Systems',),
    '한화에어로스페이스': ('Hanwha Aerospace',),
    '한화오션': ('Hanwha Ocean',),
    '현대자동차': ('Hyundai Motor', 'Hyundai Motor Company'),
    '현대로템': ('Hyundai Rotem',),
    '기아': ('Kia', 'Kia Corporation'),
    '한국항공우주': ('KAI', 'Korea Aerospace Industries'),
    'LG에너지솔루션': ('LG Energy Solution',),
    'LG전자': ('LG Electronics',),
    'POSCO홀딩스': ('POSCO Holdings',),
    '포스코DX': ('POSCO DX',),
    '셀트리온': ('Celltrion',),
    '삼성바이오로직스': ('Samsung Biologics',),
    'NAVER': ('NAVER', 'Naver'),
    '카카오': ('Kakao',),
    '두산에너빌리티': ('Doosan Enerbility',),
    'HD현대일렉트릭': ('HD Hyundai Electric',),
    '알테오젠': ('Alteogen',),
    '삼성SDI': ('Samsung SDI',),
    '삼성전기': ('Samsung Electro-Mechanics', 'Samsung Electro Mechanics'),
    '삼성중공업': ('Samsung Heavy Industries',),
    '현대모비스': ('Hyundai Mobis',),
    '현대건설': ('Hyundai E&C', 'Hyundai Engineering & Construction'),
    'SK이노베이션': ('SK Innovation',),
    'SK텔레콤': ('SK Telecom',),
    'SK스퀘어': ('SK Square',),
    '한국전력공사': ('Korea Electric Power', 'KEPCO', 'Korea Electric Power Corporation'),
    'LIG디펜스앤에어로스페이스': ('LIG Nex1', 'LIG Defense & Aerospace', 'LIG Defence & Aerospace'),
    '대우건설': ('Daewoo E&C', 'Daewoo Engineering & Construction'),
    'LG화학': ('LG Chem',),
    '에코프로': ('Ecopro',),
    '에코프로비엠': ('Ecopro BM',),
    '한미반도체': ('Hanmi Semiconductor',),
    '두산로보틱스': ('Doosan Robotics',),
    'KB금융': ('KB Financial', 'KB Financial Group'),
    '신한지주': ('Shinhan Financial', 'Shinhan Financial Group'),
    '하나금융지주': ('Hana Financial', 'Hana Financial Group'),
    '우리금융지주': ('Woori Financial', 'Woori Financial Group'),
    '삼성생명': ('Samsung Life Insurance',),
    '미래에셋증권': ('Mirae Asset Securities',),
    '롯데케미칼': ('Lotte Chemical',),
    '삼성E&A': ('Samsung E&A',),
    '삼성화재해상보험': ('Samsung Fire & Marine Insurance', 'Samsung Fire and Marine'),
    '현대제철': ('Hyundai Steel',),
    'HD현대중공업': ('HD Hyundai Heavy Industries',),
    'HD한국조선해양': ('HD Korea Shipbuilding & Offshore Engineering', 'Korea Shipbuilding & Offshore Engineering'),
    'HMM': ('HMM',),
}

COMPACT_SUBJECTS = {
    '하나·우리금융': ('하나금융지주', '우리금융지주'),
    '우리·하나금융': ('우리금융지주', '하나금융지주'),
}
NEWS_LABEL_PREFIX = r'(?:\[(?:속보|단독|종합|공시|breaking)\]\s*)*'
END = r'(?:\s*[,，:]|(?:은|는|이|가)\s|\s+)'


def joint_subject_end(name, sentence):
    """Return end of the entire shared subject, retaining original evidence text."""
    for compact, names in COMPACT_SUBJECTS.items():
        pattern = re.escape(compact).replace('·', r'\s*[·ㆍ]\s*')
        match = re.match(r'^\s*' + NEWS_LABEL_PREFIX + r'["“\'‘]*' + pattern + END, sentence)
        if name in names and match:
            return match.end()
    lookup = {alias: official for official, aliases in COMPANY_ALIASES.items()
              for alias in (official,) + aliases}
    terms = '|'.join(re.escape(x) for x in sorted(lookup, key=len, reverse=True))
    match = re.match(r'^\s*' + NEWS_LABEL_PREFIX + r'["“\'‘]*(?P<subjects>(?:' + terms + r')(?:\s*[·ㆍ]\s*(?:'
                     + terms + r'))+)' + END, sentence)
    if match:
        parts = re.split(r'\s*[·ㆍ]\s*', match['subjects'])
        if name in [lookup[part] for part in parts]:
            return match.end()
    return None


def latin_name_has_identity(name, text, code=None):
    """An English dictionary token is not a listed-company identity."""
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9& .-]*', name):
        return True
    # Exact brand case; never interpret New/new as NEW or nice as NICE.
    boundary = r'(?<![A-Za-z0-9가-힣])' + re.escape(name) + r'(?=(?:은|는|이|가|와|과|에게|에)?(?:[^A-Za-z0-9가-힣]|$))'
    for match in re.finditer(boundary, text):
        tail = text[match.end():]
        if code and re.match(r'\s*\(\s*' + re.escape(code) + r'\s*\)', tail):
            return True
        # Korean corporate reporting can name GST/ISC/NEW without a ticker.
        # Only the local sentence counts; Korean text elsewhere cannot license it.
        start = max(text.rfind(c, 0, match.start()) for c in '.!?;\n') + 1
        end = re.search(r'[.!?;\n]', tail)
        sentence = text[start:match.end() + (end.start() if end else len(tail))]
        if re.search(r'[가-힣]', sentence) and re.match(r'(?:\s*(?:은|는|이|가|와|과|에게|에)\s|\s*[,，:]|\s+)', tail):
            return True
    return False


_EN_END = (r'(?:은|는|이|가|을|를|와|과|의|에|에게|에서|으로부터|로부터|으로|로|도|만)?'
           r'(?:[^가-힣A-Za-z0-9]|$)')


def _exact_case_alias(alias):
    """HMM·KAI·NAVER처럼 짧은 영문 약어는 대소문자를 구분한다."""
    return alias.isupper() and ' ' not in alias and len(alias) <= 5


def _english_alias_parts(name):
    parts = []
    for alias in EN_COMPANY_ALIASES.get(name, ()):
        escaped = re.escape(alias)
        parts.append(r'(?-i:' + escaped + r')' if _exact_case_alias(alias)
                     else r'(?i:' + escaped + r')')
    return parts


def company_identity_terms(name):
    """KRX 공식명·한국어 언론 별칭·검증된 영문 별칭을 한 정규식 대안으로 묶는다."""
    parts = [re.escape(n) for n in (name,) + COMPANY_ALIASES.get(name, ())]
    parts.extend(_english_alias_parts(name))
    return '(?:' + '|'.join(parts) + ')'


def _has_english_alias_mention(name, text):
    parts = _english_alias_parts(name)
    if not parts:
        return False
    pattern = (r'(?<![가-힣A-Za-z0-9])(?:' + '|'.join(parts) + r')'
               + r'(?=' + _EN_END + r')')
    return bool(re.search(pattern, text))


def _build_en_alias_pattern():
    parts = []
    for aliases in EN_COMPANY_ALIASES.values():
        for alias in aliases:
            escaped = re.escape(alias)
            parts.append(r'(?-i:' + escaped + r')' if _exact_case_alias(alias)
                         else r'(?i:' + escaped + r')')
    return re.compile(r'(?<![가-힣A-Za-z0-9])(?:' + '|'.join(parts) + r')(?=' + _EN_END + r')')


_EN_ALIAS_PATTERN = _build_en_alias_pattern()


def mentions_korean_company_english(text):
    """영문 기사 본문에 국내 상장사 영문 별칭이 등장하는지 확인한다."""
    return bool(_EN_ALIAS_PATTERN.search(str(text or '')))


def has_company_mention(name, text, code=None):
    if _has_english_alias_mention(name, text):
        return True
    if not latin_name_has_identity(name, text, code):
        return False
    names = (name,) + COMPANY_ALIASES.get(name, ())
    pattern = (r'(?<![가-힣A-Za-z0-9])(?:' + '|'.join(re.escape(n) for n in names)
               + r')(?=' + _EN_END + r')')
    return bool(re.search(pattern, text, re.I)) or any(
        joint_subject_end(name, line) is not None for line in re.split(r'[\n;]', text))
