"""Read models for the store's live board."""
from math import ceil

from .db import TODAY


def experience(c, scenario, start, end, as_of):
    if scenario == 'stale':
        as_of = min(as_of, 825)
    rows = c.execute("""
        SELECT o.channel, s.wait_minutes, s.feedback, s.feedback_minute,
               COALESCE(s.ready_minute <= ?, 0) AS observed_ready
        FROM orders o LEFT JOIN service_observations s ON o.id = s.order_id
        WHERE o.shop='tea_001' AND o.scenario=? AND o.day=? AND o.status='confirmed'
          AND o.minute>=? AND o.minute<? AND o.available_minute<=?
        ORDER BY s.feedback_minute DESC, o.id
    """, (as_of, scenario, TODAY, start, end, as_of)).fetchall()
    waits = sorted(row['wait_minutes'] for row in rows if row['observed_ready'])
    feedback = [dict(text=row['feedback'], minute=row['feedback_minute'], channel=row['channel'],
                     tone={'出杯及时': 'positive', '等待时间较长': 'negative'}.get(row['feedback'], 'neutral'))
                for row in rows if row['feedback'] and row['feedback_minute'] <= as_of]
    return {'observed': len(waits), 'orders': len(rows), 'as_of': as_of,
            'p90': waits[ceil(len(waits) * .9)-1] if waits else None,
            'slow': sum(wait >= 15 for wait in waits),
            'feedback_count': len(feedback),
            'care_count': sum(row['tone'] == 'negative' for row in feedback),
            'feedback': feedback[:6]}


def dashboard_summary(sales, service, ads):
    """Describe the current dashboard window without making a delivery decision."""
    from .tools import sales_condition
    status, title = sales_condition(sales)
    scope = sales['scope']
    base = {'status':status, 'title':title, 'scope':scope, 'snapshot_id':sales['snapshot_id']}
    if status=='unavailable':
        return {**base, 'action':'等交易与对比数据补齐后，再判断本时段变化。'}

    if service['observed']>=8 and service['slow']/service['observed']>=.3:
        return {**base, 'status':'attention','title':'近期出杯偏慢','focus':'service',
                'detail':f"本窗口已出杯样本 {service['observed']} 单，其中 {service['slow']} 单至少等了 15 分钟。",
                'action':'复核当前积单与岗位安排，随后查看出杯时间和退款。'}

    if status in ('low','high'):
        rows=[r for r in sales['dimensions']['category1'] if r['delta']*sales['delta']>0]
        head=max(rows,key=lambda row:abs(row['delta'])) if rows else None
        detail=(f"同向变化最大的品类为「{head['name']}」，较可比时段 {head['delta']/100:+,.2f} 元。"
                if head else f"全店较可比时段 {sales['delta']/100:+,.2f} 元。")
        return {**base, 'detail':detail, 'focus':'sales',
                'action':'可继续核对对应商品、渠道以及同期的现场情况。'}

    if scope['end']-scope['start']>=30:
        plans=[]
        for row in ads['groups']['plan']:
            if row['spend']<3000 or not row['baseline_spend'] or not row['baseline']:
                continue
            baseline_roas=row['baseline']/row['baseline_spend']
            change=row['roas']/baseline_roas-1
            if change<=-.25:
                plans.append((change,row))
        if plans:
            change, plan=min(plans,key=lambda item:item[0])
            cutoff=ads['cutoff']
            return {**base, 'status':'attention', 'title':f"投流计划「{plan['name']}」投产比偏低",
                    'focus':'ads','entity':plan['name'],
                    'detail':f"今日完整小时截至 {cutoff//60:02d}:{cutoff%60:02d}，平台投产比较可比时段 {change:+.0%}。",
                    'action':'核对对应计划与核销记录，再决定是否调整投放。'}
    return {**base, 'title':'平稳经营中'}


def dashboard_snapshot(c, scenario, minute, period):
    from .agent import now
    from .footfall import forecast
    from .merchandising import live_overview
    from .tools import ad_performance, get_events, query_sales
    sales=query_sales(c,scenario,period,minute=minute)
    hourly=sales if period=='hour' else query_sales(c,scenario,'hour',minute=minute)
    window=hourly['scope']
    ops=experience(c,scenario,480,minute,minute)
    recent=experience(c,scenario,window['start'],window['end'],hourly['watermark'])
    ads=ad_performance(c,scenario,minute)
    actions=[dict(r) for r in c.execute("""SELECT a.* FROM actions a JOIN cases k ON k.id=a.case_id
        WHERE k.scenario=? AND a.status IN ('pending','review') ORDER BY a.rowid DESC LIMIT 12""",(scenario,))]
    return {'sales':sales,'ads':ads,'experience':ops,'footfall':forecast(c,scenario,minute),
            'events':get_events(c,scenario,'today',minute=minute),
            'merchandising':live_overview(c,scenario,minute),'actions':actions,
            'live_summary':dashboard_summary(hourly,recent,ads),
            'snapshot':{'id':sales['snapshot_id'],'day':sales['scope']['current'][-1],
                        'as_of':sales['scope']['as_of'],'sales_watermark':min(sales['watermark'],sales['scope']['end']),
                        'generated_at':now()}}
