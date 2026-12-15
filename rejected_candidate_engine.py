"""Audit rejected candidates separately from recommendations and score learning."""
import json
import math
from pathlib import Path
from datetime import datetime, date
from zoneinfo import ZoneInfo
from chart_engine import get_price_history

FILE = Path('data/rejected_candidates.json')
HORIZONS = (1, 3, 5)


def _valid_close(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value > 0)


def _valid_point(point):
    """이미 검증된 관찰값인지. 날짜·종가·수익률이 모두 완전해야 보존 대상이다."""
    return (isinstance(point, dict)
            and isinstance(point.get('date'), str) and bool(point.get('date'))
            and _valid_close(point.get('close'))
            and isinstance(point.get('return_pct'), (int, float))
            and not isinstance(point.get('return_pct'), bool)
            and math.isfinite(point['return_pct']))


def _measured_points(evaluation):
    checkpoints = evaluation.get('checkpoints') if isinstance(evaluation, dict) else None
    if not isinstance(checkpoints, dict):
        return {}
    kept = {}
    for horizon, point in checkpoints.items():
        try:
            index = int(horizon)
        except (TypeError, ValueError):
            continue
        if index in HORIZONS and _valid_point(point):
            kept[str(index)] = point
    return kept


def _usable_evaluation(evaluation):
    """종가 조회가 실패해도 지켜야 할 기존 관찰값이 있는지."""
    if not isinstance(evaluation, dict):
        return False
    if evaluation.get('status') == 'tracking' and _valid_close(evaluation.get('base_close')):
        return True
    return bool(_measured_points(evaluation))


def keep_measured_evaluation(fresh, previous, *, code=None):
    """가격 조회 실패·부분 응답이 이미 검증된 evaluation/checkpoints를 지우지 않게 한다.

    야후가 미완성 마지막 일봉을 보내거나 일시적으로 빈 응답을 주면 점검이
    `missing_decision_close`로 끝난다. 그때 기존 기록을 비우면 탈락 종목의
    이후 성과가 영구히 사라지므로(2026-12-14 `50cd0da11` 사고) 기존 값을 유지한다.
    """
    if not _usable_evaluation(previous):
        return fresh
    if fresh.get('status') != 'tracking':
        print('REJECTION EVAL KEPT:', code, 'status:', previous.get('status'),
              'fresh:', fresh.get('status'))
        return previous
    same_base = (previous.get('base_date') == fresh.get('base_date')
                 and previous.get('base_close') == fresh.get('base_close'))
    merged = dict(fresh)
    kept = {}
    if same_base:
        # 부분 응답으로 빠진 기간만 기존 값으로 채우고, 새로 계산된 값이 있으면 그것을 쓴다.
        kept = _measured_points(previous)
    fresh_points = _measured_points(fresh)
    kept.update(fresh_points)
    merged['checkpoints'] = {horizon: kept[horizon]
                             for horizon in sorted(kept, key=int)}
    if same_base and set(kept) - set(fresh_points):
        print('REJECTION EVAL PARTIAL:', code, 'kept:',
              sorted(set(kept) - set(fresh_points), key=int))
    return merged


def _review_rows(code, day, price_cache):
    """관찰 기록용 일봉.

    야후는 장 마감 직후 미완성 마지막 행(`close: None`)을 함께 주며, 엄격 조회는 이제
    그런 꼬리 행만 잘라내고 완료된 일봉은 그대로 돌려준다. 그래도 다른 이유로 빈 응답이
    오면 관찰 기록은 완료된 종가만 쓰므로(아래 `valid`) 완화 조회로 한 번 더 읽는다.
    """
    rows = get_price_history(code, cache=price_cache, start_date=day)
    if rows:
        return rows
    return get_price_history(code, cache=price_cache, start_date=day,
                             allow_missing_close=True)


def track_rejections(rejections, *, now=None, price_cache=None, historical=None):
    now = now or datetime.now(ZoneInfo('Asia/Seoul'))
    if now.tzinfo is None:
        raise ValueError('timezone required')
    now = now.astimezone(ZoneInfo('Asia/Seoul'))
    records = json.loads(FILE.read_text()) if FILE.exists() else []
    # Historical observations require an explicit dated source; never backdate live rows.
    for item in rejections:
        code = item.get('code', '')
        if not isinstance(code, str) or len(code) != 6 or not code.isdigit():
            continue
        decision_at = historical['decision_at'] if historical else now.isoformat()
        observed = datetime.fromisoformat(decision_at)
        if observed.tzinfo is None or observed > now:
            raise ValueError('invalid observation timestamp')
        key = (observed.astimezone(ZoneInfo('Asia/Seoul')).date().isoformat(), code,
               item.get('stage'), item.get('reason'))
        if any(tuple(r['key']) == key for r in records):
            continue
        records.append({'key': list(key), 'name': item.get('name'), 'code': code,
                        'decision_at': decision_at, 'recorded_at': now.isoformat(),
                        'decision': 'rejected_or_held', 'stage': item.get('stage'),
                        'reason': item.get('reason'), 'evidence': item.get('evidence', {}),
                        'provenance': historical or {'source': 'runtime_analysis'},
                        'evaluation': {}})
    for record in records:
        day = record['key'][0]
        # Historical returns are an exclusion audit, never a simulated buy signal.
        rows = _review_rows(record['code'], day, price_cache)
        def valid(row):
            value = row.get('close')
            return (row.get('source') == 'YAHOO_REGULAR_CLOSE'
                    and isinstance(value, (int, float)) and not isinstance(value, bool)
                    and math.isfinite(value) and value > 0)
        rows = sorted({r['date']: r for r in rows if valid(r)}.values(), key=lambda r: r['date'])
        # Freeze the reference close to the actual decision date; no previous-day substitution.
        base = next((r for r in rows if r['date'] == day), None)
        future = [r for r in rows if day < r['date'] <= now.date().isoformat()]
        evaluation = {'status': 'missing_decision_close', 'reference': 'decision_day_close',
                      'interpretation': 'exclusion_audit_not_tradable_return', 'checkpoints': {}}
        if base:
            evaluation.update(status='tracking', base_date=day, base_close=base['close'],
                              price_source=base['source'])
            for horizon in HORIZONS:
                if len(future) >= horizon:
                    row = future[horizon - 1]
                    evaluation['checkpoints'][str(horizon)] = {
                        'date': row['date'], 'close': row['close'],
                        'return_pct': round((row['close'] / base['close'] - 1) * 100, 4)}
        record['evaluation'] = keep_measured_evaluation(
            evaluation, record.get('evaluation'), code=record['code'])
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_suffix('.tmp')
    tmp.write_text(json.dumps(records, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(FILE)
    print('제외·보류 관찰 기록:', len(records), '(추천·학습 가산점과 분리)')
    return records
