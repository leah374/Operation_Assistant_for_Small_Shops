"""Render a short store-owner brief from verified findings."""

MECHANISMS = {
    'channel_pause': ('{channel}暂停接单是目前证据最充分的解释。',
                      '确认平台已恢复接单，再看该渠道的访问能否重新转成订单。'),
    'service': ('出杯变慢、退款增加，履约压力解释了部分下滑。',
                '先处理待出杯订单和积压退款，再复查下一窗口的出杯时长和退款。'),
    'price': ('优惠变动是当前优先排查的解释。',
              '先排查折扣叠加，挑同款做一轮较浅优惠，比较净销售额和订单表现。'),
    'promotion': ('活动时段的订单与销售变化支持活动带动增长。',
                  '先维持活动范围，核对门店承担的优惠和核销，再决定是否续券或加预算。'),
    'weather': ('雨后的销售表现更符合外部需求走弱。',
                '先维持外卖承接，按实际订单安排高峰人手，雨停后对照到店客流。'),
}

FACTORS = {'paid_orders_effect':'订单变化',
           'ticket_paid_effect':'每单实收变化',
           'refund_effect':'退款变化'}


def build(sales, triage, candidates, events, actions, question, *, ads=None, funnel=None, merchandising=None):
    from .agent import money, signed
    from .tools import PERIODS

    supported=[row for row in candidates if row['status']=='supported']
    main=supported[0] if supported else None
    factor=max(triage['formula']['components'],key=lambda row:abs(row['effect']),default=None)
    change=sales['delta']
    channel=question.get('scope',{}).get('channel')
    event_type=None
    if main:
        event=events[main['evidence_ids'][0]]
        event_type=event['type']
        message,action=MECHANISMS.get(event_type,(main['title']+'有当期证据支持。',main['action']))
        conclusion=message.format(channel=event.get('channel') if event.get('channel') not in ('全部',None) else '相关渠道')
        if event_type=='price' and factor and factor['factor']=='ticket_paid_effect' and factor['effect']<0:
            conclusion='销售额下滑主要来自每单实收变少，优惠加深是最有证据的解释。'
        if event_type=='promotion' and any(row['factor']=='ticket_paid_effect' and row['effect']<0
                                           for row in triage['formula']['components']):
            conclusion='活动窗口订单增多带动销售额上涨，优惠同时压低了每单实收。'
        if len({row['lane'] for row in supported})>1:
            conclusion='店内变化与外部需求都有同期证据。'+conclusion
    elif channel:
        conclusion=f'下滑主要集中在{channel}的订单，接单状态待确认。'
        action='先查这个渠道的接单开关和营业设置，再决定是否恢复接单。'
    else:
        direction='下降' if change<0 else '上涨' if change>0 else '持平'
        conclusion=f'净销售额{direction}，现有证据还不足以确定主因。'
        action=actions[0]['title']

    uncertainty='现有对照支持方向判断，影响金额有待进一步验证。' if main else '需要更多同一时段的证据。'
    if question.get('question'):
        uncertainty='需要店主确认对应时段的现场情况。'
    elif ads and 'error' not in ads:
        uncertainty='广告只关联到部分核销订单，投流带来的增量仍待验证。'
    elif event_type=='service':
        uncertainty='退款可以量化，未成交的顾客流失仍待核实。'
    elif event_type=='weather':
        excluded=any(row['status']=='refuted' and
                     events[row['evidence_ids'][0]]['type']=='competitor' and
                     not events[row['evidence_ids'][0]]['aligned'] for row in candidates)
        if excluded:
            uncertainty='已排除晚于观察窗生效的竞品优惠，降雨影响金额仍待验证。'

    if merchandising:
        review,row=merchandising
        conclusion=(f"「{row['name']}」建议{row['recommendation']}。"
                    if review=='launch-review' else '活动效果以核销和同窗净销售额复盘。')
        action=actions[0]['title']

    evidence=f"{PERIODS[sales['scope']['period']]}净销售额较可比基线 {signed(change)}"
    actual,baseline=triage['actual'],triage['baseline']
    if event_type=='price' and actual['paid_orders'] and baseline['paid_orders']:
        ticket=actual['paid_fen']/actual['paid_orders']-baseline['paid_fen']/baseline['paid_orders']
        evidence+=f"，每单实收{signed(ticket)}"
    elif event_type=='promotion' and actual['paid_orders']>baseline['paid_orders']:
        evidence+=f"，多 {actual['paid_orders']-baseline['paid_orders']} 笔支付订单"
    elif event_type=='service' and actual['refund_fen']>baseline['refund_fen']:
        evidence+=f"，成功退款多 {money(actual['refund_fen']-baseline['refund_fen'])}"
    elif (channel or event_type=='channel_pause') and (funnel or {}).get('status')=='ok' and (
            funnel['channel']==(channel or event['channel']) and funnel['actual_visits']>0 and not funnel['actual_orders']):
        evidence+=f"，{funnel['channel']}有 {funnel['actual_visits']} 次访问，未产生成交"
    elif channel or event_type=='channel_pause':
        affected=channel or event['channel']
        row=next((row for row in sales['dimensions']['channel'] if row['name']==affected),None)
        if row:
            evidence+=f"，{affected} {signed(row['delta'])}"
    elif factor and abs(factor['effect'])>=100:
        evidence+=f"，其中{FACTORS[factor['factor']]}对应 {signed(factor['effect'])}"
    return {'conclusion':conclusion,'suggestion':action,'uncertainty':uncertainty,'evidence':evidence+'。'}
