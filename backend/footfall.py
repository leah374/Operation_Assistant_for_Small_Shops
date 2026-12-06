"""Short-horizon store-entry forecast based on completed counter buckets."""
import json
from datetime import date, timedelta
from math import ceil
from random import Random
from statistics import mean, median

from .db import SCENARIOS, TODAY

BUCKET = 15
TREND_BUCKET = 5
MIN_PEERS = 4
REPORT_DELAY = 2
STORE = 'tea_001'


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS footfall_counts(
        store_id TEXT NOT NULL, scenario TEXT NOT NULL, day TEXT NOT NULL,
        start_minute INTEGER NOT NULL, entry_count INTEGER NOT NULL CHECK(entry_count>=0),
        available_minute INTEGER NOT NULL, quality TEXT NOT NULL, source TEXT NOT NULL,
        PRIMARY KEY (store_id, scenario, day, start_minute))""")
    if not c.execute("SELECT 1 FROM settings WHERE key='footfall_fixture_v1'").fetchone():
        _seed_counts(c)
    _migrate_trend_counts(c)


def _seed_counts(c):
    # Separate counter fixture. No POS orders, coupon redemptions or ad clicks feed this table.
    today = date.fromisoformat(TODAY)
    hourly_entries = (10, 14, 19, 30, 40, 42, 30, 27, 34, 46, 49, 43, 29, 16)
    rows = []
    for days_ago in range(63, -1, -1):
        day = today-timedelta(days=days_ago)
        for scenario in ('base',) if days_ago else SCENARIOS:
            rng = Random(f'entry_counter:{day}:{scenario}')
            day_factor = rng.uniform(.72, 1.30) * (1.12 if day.weekday() >= 5 else 1.0)
            for hour, hourly in enumerate(hourly_entries, start=8):
                factor = day_factor
                if hour >= 11 and scenario in ('demand', 'mixed'):
                    factor *= .73
                if 12 <= hour < 17 and scenario == 'promotion':
                    factor *= 1.48
                for index, share in enumerate((.22, .27, .29, .22)):
                    start = hour*60 + index*BUCKET
                    count = max(0, round(hourly*share*factor+rng.uniform(-1.4, 1.4)))
                    ready = start + BUCKET + REPORT_DELAY
                    # This replay scenario exercises a delayed door-counter feed as well.
                    quality = 'delayed' if scenario == 'stale' and ready > 825 else 'ok'
                    rows.append((STORE,scenario,day.isoformat(),start,count,ready,quality,'simulated_door_counter'))
    c.executemany('INSERT OR IGNORE INTO footfall_counts VALUES(?,?,?,?,?,?,?,?)',rows)
    c.execute("INSERT INTO settings VALUES('footfall_fixture_v1','true')")


def _migrate_trend_counts(c):
    c.execute("""CREATE TABLE IF NOT EXISTS footfall_counts_5m(
        store_id TEXT NOT NULL, scenario TEXT NOT NULL, day TEXT NOT NULL,
        start_minute INTEGER NOT NULL, entry_count INTEGER NOT NULL CHECK(entry_count>=0),
        available_minute INTEGER NOT NULL, quality TEXT NOT NULL,
        PRIMARY KEY (store_id, scenario, day, start_minute))""")
    if c.execute("SELECT 1 FROM settings WHERE key='footfall_fixture_5m_v1'").fetchone():
        return

    def trend_rows():
        for row in c.execute('SELECT * FROM footfall_counts'):
            # Simulate five-minute pulses while preserving the original fifteen-minute total.
            rng = Random(f"entry_counter_5m:{row['day']}:{row['scenario']}:{row['start_minute']}")
            counts = [0] * (BUCKET // TREND_BUCKET)
            for _ in range(row['entry_count']):
                counts[rng.randrange(len(counts))] += 1
            for index, count in enumerate(counts):
                start = row['start_minute'] + index*TREND_BUCKET
                ready = start + TREND_BUCKET + REPORT_DELAY
                quality = row['quality']
                if row['scenario'] == 'stale' and quality in ('ok','delayed'):
                    quality = 'delayed' if ready>825 else 'ok'
                yield row['store_id'], row['scenario'], row['day'], start, count, ready, quality
    c.executemany('INSERT OR IGNORE INTO footfall_counts_5m VALUES(?,?,?,?,?,?,?)', trend_rows())
    c.execute("INSERT INTO settings VALUES('footfall_fixture_5m_v1','true')")


def recent_counts(c, scenario, minute):
    """Five-minute store-entry observations and same-weekday reference medians."""
    shop = c.execute('SELECT opens,closes FROM store_profiles WHERE store_id=?',(STORE,)).fetchone()
    end = min(shop['closes'], minute//TREND_BUCKET*TREND_BUCKET)
    start = max(shop['opens'], end-60)
    days = [(date.fromisoformat(TODAY)-timedelta(weeks=i)).isoformat() for i in range(1,9)]
    historical, actual = {}, {}
    if start < end:
        placeholders = ','.join('?' for _ in days)
        rows = c.execute(f"""SELECT day,start_minute,entry_count FROM footfall_counts_5m
            WHERE store_id=? AND quality='ok' AND start_minute>=? AND start_minute<?
              AND ((scenario='base' AND day IN ({placeholders}))
                   OR (scenario=? AND day=? AND available_minute<=?))""",
            (STORE,start,end,*days,scenario,TODAY,minute))
        for day, tick, count in rows:
            if day==TODAY:
                actual[tick] = count
            else:
                historical.setdefault(tick,[]).append(count)
    segments = []
    for tick in range(start,end,TREND_BUCKET):
        samples = historical.get(tick,[])
        segments.append({'start':tick, 'end':tick+TREND_BUCKET, 'actual':actual.get(tick),
                         'baseline':median(samples) if len(samples)>=MIN_PEERS else None})
    return {'window':[start,end] if segments else None, 'segments':segments,
            'source':'模拟门口进店计数', 'bucket_minutes':TREND_BUCKET}


def _slots(start, end):
    first = start//BUCKET*BUCKET
    return [(max(start,tick), min(end,tick+BUCKET), tick) for tick in range(first,end,BUCKET)
            if max(start,tick) < min(end,tick+BUCKET)]


def _profile(day_counts, slots):
    if any(tick not in day_counts for _,_,tick in slots):
        return None
    return [day_counts[tick]*(end-start)/BUCKET for start,end,tick in slots]


def _profiles(days, slots):
    return [profile for counts in days if (profile := _profile(counts,slots)) is not None]


def _observed_adjustment(actual, typical):
    if actual is None or not typical:
        return 1.0
    typical_count = median(sum(row) for row in typical)
    if typical_count < 12:
        return 1.0
    # Shrink a single hour's deviation and cap its impact on the next hour.
    deviation = sum(actual)/typical_count-1
    return 1+.55*max(-.35,min(.35,deviation))


def _compare_methods(daily, recent, future):
    errors = []
    if recent:
        for i, counts in enumerate(daily):
            prior = daily[max(0,i-8):i]
            future_prior = _profiles(prior,future)
            recent_prior = _profiles(prior,recent)
            target = _profile(counts,future)
            observed = _profile(counts,recent)
            if min(len(future_prior),len(recent_prior)) < MIN_PEERS or target is None or observed is None:
                continue
            baseline = sum(median(values) for values in zip(*future_prior))
            adjusted = baseline*_observed_adjustment(observed,recent_prior)
            errors.append((abs(baseline-sum(target)),abs(adjusted-sum(target))))
    base_mae = mean(pair[0] for pair in errors) if errors else None
    adjusted_mae = mean(pair[1] for pair in errors) if errors else None
    return {'samples':len(errors),'baseline_mae':round(base_mae,1) if errors else None,
            'adjusted_mae':round(adjusted_mae,1) if errors else None,
            'use_adjustment':len(errors)>=5 and base_mae>0 and adjusted_mae<=base_mae*.95}


def _hints(c, scenario, start, end, as_of):
    available = f'{TODAY}T{as_of//60:02d}:{as_of%60:02d}:00+08:00'
    rows = c.execute("""SELECT id,kind,starts,ends,source_name,payload FROM external_snapshots
        WHERE scenario=? AND target_day=? AND published_at<=? AND fetched_at<=?
          AND starts<? AND ends>? AND quality='ok' AND kind IN ('weather','district')
        ORDER BY published_at DESC,id""",(scenario,TODAY,available,available,end,start))
    hints = {}
    for row in rows:
        if row['kind'] in hints:
            continue
        payload = json.loads(row['payload'])
        hints[row['kind']]=({'id':row['id'],'kind':row['kind'],'text':payload['fact'],'source':row['source_name']}
                            if row['kind']!='weather' or payload.get('rain_probability',0)>=.6 else None)
    campaign = c.execute("""SELECT id,payload FROM campaign_schedule WHERE scenario=? AND target_day=?
        AND known_at<=? AND starts<? AND ends>? AND status='confirmed' ORDER BY known_at DESC LIMIT 1""",
                         (scenario,TODAY,available,end,start)).fetchone()
    if campaign:
        hints['campaign']={'id':campaign['id'],'kind':'campaign','text':json.loads(campaign['payload'])['fact'],
                           'source':'模拟活动排期'}
    return [hint for hint in hints.values() if hint is not None]


def forecast(c, scenario, minute):
    shop = c.execute('SELECT opens,closes FROM store_profiles WHERE store_id=?',(STORE,)).fetchone()
    start, end = max(shop['opens'],minute), min(shop['closes'],minute+60)
    result = {'metric':'store_entries','day':TODAY,'as_of':minute,'window':[start,end],
              'source':'模拟门口进店计数','definition':'进店人次，重复进店可重复计数'}
    if end<=start:
        return {**result,'status':'closed','message':'接下来一小时没有营业时段。'}
    future = _slots(start,end)
    today = date.fromisoformat(TODAY)
    days = [(today-timedelta(weeks=i)).isoformat() for i in range(9,0,-1)]
    historical = {day:{} for day in days}
    actual = {}
    end_of_latest_complete = (minute-REPORT_DELAY)//BUCKET*BUCKET
    recent = (_slots(end_of_latest_complete-60,end_of_latest_complete)
              if end_of_latest_complete-60>=shop['opens'] else [])
    day_args = ','.join('?' for _ in days)
    rows = c.execute(f"""SELECT day,start_minute,entry_count FROM footfall_counts
        WHERE store_id=? AND quality='ok'
          AND ((scenario='base' AND day IN ({day_args})) OR
               (scenario=? AND day=? AND available_minute<=? AND start_minute+?<=?))""",
                     (STORE,*days,scenario,TODAY,minute,BUCKET,minute))
    for day,tick,count in rows:
        target = actual if day==TODAY else historical[day]
        target[tick] = count
    references = [(day,profile) for day in days
                  if (profile := _profile(historical[day],future)) is not None][-8:]
    if len(references)<MIN_PEERS:
        return {**result,'status':'insufficient_history','sample_days':[day for day,_ in references],
                'message':'同星期同时间段的完整客流记录不足，暂时无法估算。'}
    reference_days = [day for day,_ in references]
    profiles = [profile for _,profile in references]
    validation = _compare_methods(list(historical.values()),recent,future)
    recent_profile = _profile(actual,recent) if recent else None
    recent_history = _profiles([historical[day] for day in reference_days],recent) if recent else []
    factor = (_observed_adjustment(recent_profile,recent_history)
              if validation['use_adjustment'] and len(recent_history)>=MIN_PEERS else 1)
    segments = []
    rates = []
    cumulative = 0.0
    for (left,right,_),values in zip(future,zip(*profiles)):
        expected = median(values)*factor
        before = round(cumulative)
        cumulative += expected
        rates.append(expected/(right-left))
        segments.append({'start':left,'end':right,'expected':round(cumulative)-before})
    totals = [sum(profile) for profile in profiles]
    peak = segments[max(range(len(segments)),key=rates.__getitem__)]
    return {**result,'status':'ok','expected':round(cumulative),
            'history_range':[int(min(totals)),ceil(max(totals))],'sample_days':reference_days,
            'segments':segments,'peak':peak,'adjustment_pct':round((factor-1)*100,1),
            'recent':{'window':[recent[0][0],recent[-1][1]], 'observed':int(sum(recent_profile))}
                     if recent_profile is not None else None,
            'validation':validation,'hints':_hints(c,scenario,start,end,minute),
            'advice':'客流较集中的时段前，先检查茶底、杯材和出杯岗位，按实际进店情况小批量补料。'}
