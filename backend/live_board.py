"""Read models for the store's live board."""
from math import ceil

from .analysis_data import feedback_tone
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
                     tone=feedback_tone(row['feedback']))
                for row in rows if row['feedback'] and row['feedback_minute'] <= as_of]
    return {'observed': len(waits), 'orders': len(rows), 'as_of': as_of,
            'p90': waits[ceil(len(waits) * .9)-1] if waits else None,
            'slow': sum(wait >= 15 for wait in waits),
            'feedback_count': len(feedback),
            'care_count': sum(row['tone'] == 'negative' for row in feedback),
            'feedback': feedback[:6]}


def dashboard_summary(c, scenario, sales, service, ads, events):
    """Describe the current dashboard window without making a delivery decision."""
    from .tools import sales_condition
    status, title = sales_condition(sales)
    scope = sales['scope']
    base = {'status':status, 'title':title, 'scope':scope, 'snapshot_id':sales['snapshot_id']}
    pause = max((event for event in events
                 if event['type'] == 'channel_pause' and event['status'] in ('active', 'confirmed')
                 and event['start_minute'] <= scope['as_of'] < event['end_minute']),
                key=lambda event: event['start_minute'], default=None)
    if pause:
        channel = pause['channel']
        title = '门店有暂停接单记录' if channel == '全部' else f'{channel}暂停接单'
        return {**base, 'status':'attention', 'title':title, 'focus':'onsite',
                'detail':f"{pause['payload'].get('fact') or '已有暂停接单记录'} · {pause['source']}",
                'action':'核对接单开关。准备好接单后，再确认是否恢复。'}
    if status=='unavailable':
        return {**base, 'action':'等交易与对比数据补齐后，再判断本时段变化。'}

    if service['observed']>=8 and service['slow']/service['observed']>=.3:
        return {**base, 'status':'attention','title':'近期出杯偏慢','focus':'service',
                'detail':f"本窗口已出杯样本 {service['observed']} 单，其中 {service['slow']} 单至少等了 15 分钟。",
                'action':'复核当前积单与岗位安排，随后查看出杯时间和退款。'}

    if status in ('low','high'):
        orders, baseline_orders = sales['orders'], sales['baseline_orders']
        order_delta = orders - baseline_orders
        detail = ('支付单数与历史同期相同' if not order_delta else
                  f"支付单数较历史同期{'多' if order_delta>0 else '少'} {abs(order_delta)} 单")
        if orders and baseline_orders:
            ticket_delta = (sales['aov']-sales['baseline_aov'])/100
            detail += ('，每单净额基本持平' if abs(ticket_delta)<.01 else
                       f"，每单净额{'多' if ticket_delta>0 else '少'} ¥{abs(ticket_delta):.2f}")
        factors = sales['decomposition']
        ticket_leads = factors and abs(factors['aov_effect'])>abs(factors['order_effect'])
        action = ('先核对优惠、商品组合和退款变化。' if ticket_leads else
                  '先核对各渠道来单和现场接单情况。')
        if status=='high' and order_delta>0:
            from .merchandising import growth_offer
            offer = growth_offer(c, scenario, sales)
            if offer:
                action = f"推测「{offer['name']}」拉动增长，本时段有 {offer['orders']} 单使用该优惠。"
                return {**base, 'detail':detail+'。', 'focus':'sales', 'action':action, 'offer':offer}
        return {**base, 'detail':detail+'。', 'focus':'sales', 'action':action}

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
    from .footfall import forecast, recent_counts
    from .merchandising import live_overview
    from .tools import ad_performance, get_events, query_sales
    sales=query_sales(c,scenario,period,minute=minute,include_group_counts=True)
    daily=sales if period=='today' else query_sales(c,scenario,'today',minute=minute)
    hourly=sales if period=='hour' else query_sales(c,scenario,'hour',minute=minute,include_group_counts=True)
    window=hourly['scope']
    ops=experience(c,scenario,480,minute,minute)
    recent=experience(c,scenario,window['start'],window['end'],hourly['watermark'])
    ads=ad_performance(c,scenario,minute)
    events=get_events(c,scenario,'today',minute=minute)
    drink_rows=[row for row in hourly['dimensions']['product'] if row['drink_units']]
    top_drink=max(drink_rows, key=lambda row: (row['drink_units'], row['actual']), default=None)
    actions=[dict(r) for r in c.execute("""SELECT a.* FROM actions a JOIN cases k ON k.id=a.case_id
        WHERE k.scenario=? AND a.status IN ('pending','review') ORDER BY a.rowid DESC LIMIT 12""",(scenario,))]
    return {'sales':sales,'ads':ads,'experience':ops,'footfall':forecast(c,scenario,minute),
            'trends':{'sales':{'scope':daily['scope'], 'quality':daily['quality'], 'watermark':daily['watermark'],
                               'baseline_dates':daily['baseline_dates'], 'hours':daily['dimensions']['hour']},
                      'footfall':recent_counts(c,scenario,minute)},
            'pulse':{'today':{key:daily[key] for key in ('actual','orders','aov','refund','watermark')},
                     'hour':{**{key:hourly[key] for key in ('actual','orders','watermark','scope')},
                             'drink_units':sum(row['drink_units'] for row in drink_rows),
                             'top_drink':{'name':top_drink['name'], 'units':top_drink['drink_units']} if top_drink else None},
                     'recent_service':{key:recent[key] for key in ('observed','slow')}},
            'events':events,
            'merchandising':live_overview(c,scenario,minute),'actions':actions,
            'live_summary':dashboard_summary(c,scenario,hourly,recent,ads,events['rows']),
            'snapshot':{'id':sales['snapshot_id'],'day':sales['scope']['current'][-1],
                        'as_of':sales['scope']['as_of'],'sales_watermark':min(sales['watermark'],sales['scope']['end']),
                        'generated_at':now()}}
