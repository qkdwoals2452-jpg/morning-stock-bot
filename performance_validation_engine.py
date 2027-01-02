"""평가 기간·확인 시점이 있는 완료 성과만 집계한다. 파일은 수정하지 않는다."""
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
import math
import re
from statistics import mean
from zoneinfo import ZoneInfo

SEOUL = ZoneInfo('Asia/Seoul')


def aware_timestamp(value):
    try:
        value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return value.astimezone(SEOUL) if value.tzinfo is not None else None
    except (TypeError, ValueError):
        return None


def finite_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def record_price_basis(record):
    """수익률 기준가 종류와 값. 새 스키마는 전일 종가로 대신하지 않고 대기로 둔다."""
    if record.get('entry_price_schema') == 'executable_v2':
        basis = record.get('return_basis')
        if basis == 'signal_price':
            return 'signal_price', record.get('signal_price')
        if basis == 'next_open':
            return 'next_open_price', record.get('next_open_price')
        return str(basis or 'pending'), None
    return 'start_price', record.get('start_price')


def completed_performance(records, as_of=None, horizon=5):
    # Only omission selects the live clock; invalid replay cutoffs must fail closed.
    assessed = aware_timestamp(datetime.now(timezone.utc) if as_of is None else as_of)
    excluded = Counter()
    groups = defaultdict(list)
    if assessed is None or not isinstance(horizon, int) or horizon not in (1, 3, 5, 10, 20) or isinstance(horizon, bool) or not isinstance(records, list):
        return {'status': 'invalid_input', 'samples': [], 'count': 0,
                'accuracy': None, 'average': None, 'excluded': {}}
    field = f'result_{horizon}d'
    for record in records:
        if not isinstance(record, dict):
            excluded['invalid_record'] += 1
            continue
        code = str(record.get('code', ''))
        if not re.fullmatch(r'[0-9]{6}', code) or code == '000000':
            excluded['invalid_record'] += 1
            continue
        try:
            recommended = date.fromisoformat(record.get('date', ''))
            dates = record.get('checkpoint_dates') or {}
            completed = date.fromisoformat(dates.get(field, ''))
        except (TypeError, ValueError, AttributeError):
            excluded['pending_or_missing_date'] += 1
            continue
        observed = record.get('checkpoint_observed_at') or {}
        observed = aware_timestamp(observed.get(field)) if isinstance(observed, dict) else None
        if record.get('checkpoint_method') != 'trading_sessions_v1' or observed is None:
            excluded['unverified_provenance'] += 1
            continue
        if (recommended >= assessed.date() or completed >= assessed.date()
                or observed > assessed):
            excluded['not_available_at_as_of'] += 1
            continue
        basis_type, start = record_price_basis(record)
        value = record.get(field)
        if ((completed - recommended).days < horizon or observed.date() < completed
                or not finite_number(value) or value < -100
                or not finite_number(start) or start <= 0):
            if (record.get('entry_price_schema') == 'executable_v2'
                    and (not finite_number(start) or start <= 0)):
                excluded['price_basis_pending'] += 1
            else:
                excluded['invalid_record'] += 1
            continue
        groups[(recommended.isoformat(), code)].append({
            'code': code, 'name': record.get('name', ''), 'date': recommended.isoformat(),
            'completed_date': completed.isoformat(), 'observed_at': observed.isoformat(),
            'return': value, 'horizon': horizon, 'start_price': start,
            'basis': basis_type})
    samples = []
    for key in sorted(groups):
        group = groups[key]
        # Equal percentages do not reconcile conflicting reference-price bases.
        if len({(row['completed_date'], row['return'], row['start_price'], row['basis'])
                for row in group}) != 1:
            excluded['conflicting_duplicate_group'] += len(group)
            continue
        # 같은 종목·추천일이 여러 테마에 등장해도 성과는 한 번만 센다.
        samples.append(min(group, key=lambda row: row['observed_at']))
        excluded['duplicate_rows'] += len(group) - 1
    returns = [row['return'] for row in samples]
    count = len(returns)
    basis_counts = Counter(row['basis'] for row in samples)
    legacy_only = all(row['basis'] == 'start_price' for row in samples)
    return {'status': 'available' if count else 'no_verified_outcomes',
            'as_of': assessed.isoformat(), 'horizon': horizon,
            'cutoff_policy': 'outcome_date_before_assessment_day',
            'return_basis': ('reference_price_only_before_costs' if legacy_only
                             else 'executable_price_or_mixed_before_costs'),
            'basis_counts': dict(basis_counts),
            'samples': samples, 'count': count,
            'winners': sum(value > 0 for value in returns),
            'losers': sum(value < 0 for value in returns),
            'flat': sum(value == 0 for value in returns),
            'accuracy': round(sum(value > 0 for value in returns) / count * 100, 1) if count else None,
            'average': round(mean(returns), 2) if count else None,
            'excluded': dict(excluded)}
