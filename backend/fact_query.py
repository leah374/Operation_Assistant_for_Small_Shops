"""One-shot factual questions. The model proposes a typed plan, never raw SQL."""
import json
import hashlib
import re
import zlib
from collections import defaultdict

from .db import dump, setting
from .model_gateway import invoke
from .tools import DIMENSIONS, PERIODS, ToolRunner, ledger

METRICS = {
    'net_sales':'门店净销售额', 'paid_orders':'支付订单数',
    'units':'商品件数', 'refund_fen':'成功退款金额',
    'paid_fen':'商品实收（退款前）', 'ad_spend':'广告花费',
    'ad_attributed_sales':'平台归因售券额', 'ad_roas':'广告平台投产比',
    'ad_impressions':'广告曝光量','ad_clicks':'广告点击量','events':'经营事件记录',
    'footfall_forecast':'预计到店客流',
}
FIELDS = {'net_sales':'net','paid_orders':'id','units':'qty',
          'refund_fen':'refund','paid_fen':'line_paid'}
MONEY_METRICS = {'net_sales','refund_fen','paid_fen','ad_spend','ad_attributed_sales'}
DIMENSION_WORDS = {'category1':('一级品类','品类'), 'category2':('二级品类',),
                   'product':('商品','单品'), 'channel':('渠道',),
                   'fulfillment':('履约','外卖/到店'), 'customer':('新老客','客群'),
                   'amount_band':('金额段','价格带'), 'discount_class':('优惠方式','优惠类型'),
                   'business':('订单类型','业务场景'), 'hour':('小时','时段')}


def _values(c):
    out={}
    for dim in DIMENSIONS:
        if dim in ('product','category1','category2'):
            column={'product':'name','category1':'category1','category2':'category2'}[dim]
            table='products'
        elif dim=='hour':
            out[dim]=[f'{h}:00' for h in range(8,22)]
            continue
        elif dim=='amount_band':
            out[dim]=['低于¥20','¥20–39.99','¥40–79.99','¥80及以上']
            continue
        else:
            column=dim;table='orders'
        out[dim]=[r[0] for r in c.execute(f'SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL')]
    return out


def infer_filters(c,text,filters=None,values=None):
    inferred=dict(filters or {})
    for dim,names in (values if values is not None else _values(c)).items():
        hits={name for name in names if name in text}
        if len(hits)==1:
            inferred.setdefault(dim,next(iter(hits)))
    return inferred


def _rule_spec(text, period, filters):
    if any(w in text.lower() for w in ('投流','广告','素材','投产','roas','roi','售券额','曝光')):
        ad_metrics={'花费':'ad_spend','消耗':'ad_spend','投产':'ad_roas','roas':'ad_roas',
                    'roi':'ad_roas','曝光':'ad_impressions','点击':'ad_clicks'}
        metric=next((metric for word,metric in ad_metrics.items() if word in text.lower()),'ad_attributed_sales')
        group='creative' if '素材' in text else 'plan' if '计划' in text else None
    elif any(w in text for w in ('记录了什么','什么事件','什么活动','现场情况','异常记录')):
        metric='events';group=None
    elif '退款' in text:
        metric='refund_fen';group=None
    elif '订单数' in text or '多少单' in text or '几单' in text:
        metric='paid_orders';group=None
    elif '件数' in text or '多少杯' in text or '几杯' in text:
        metric='units';group=None
    elif '退款前' in text or '商品实收' in text:
        metric='paid_fen';group=None
    else:
        metric='net_sales';group=None
    if group is None and metric in FIELDS:
        group=next((dim for dim,words in DIMENSION_WORDS.items() if any(w in text for w in words)),None)
    count=re.search(r'(?:top\s*|前\s*)([0-9]{1,2})',text.lower())
    top_n=max(1,min(10,int(count.group(1)))) if count else 5 if '前五' in text else 3
    return {'metric':metric,'period':period,'filters':filters,'group_by':group,'top_n':top_n}


def plan(c, text, period, filters):
    values=_values(c)
    ad_question=any(w in text.casefold() for w in ('广告','投流','售券额','roas','roi'))
    # An ad plan may share its name with a product category. Do not infer a
    # store-order filter from the name of a platform advertising plan.
    rules=_rule_spec(text,period,filters if ad_question else infer_filters(c,text,filters,values))
    response=invoke('fact_parser',{'question':text,'periods':PERIODS,'dimensions':DIMENSIONS,
                                   'metrics':METRICS,'known_values':values,
                                   'context_period':period,'context_filters':filters})
    out=response.get('output') or {}
    allowed_group=(*DIMENSIONS,'plan','creative',None)
    checks={}
    if response.get('status')=='ok' and isinstance(out,dict):
        metric=out.get('metric');group=out.get('group_by')
        proposed_filters=out.get('filters')
        family_ok=(group in ('plan','creative',None) if isinstance(metric,str) and metric.startswith('ad_')
                   else group is None if metric=='events' else group in (*DIMENSIONS,None))
        explicit_family=(rules['metric']=='net_sales' and metric in FIELDS if isinstance(metric,str)
                         else False)
        explicit_family=explicit_family or metric==rules['metric']
        checks={'known_metric':isinstance(metric,str) and metric in METRICS,
                'allowed_period':out.get('period') in (*PERIODS,None),
                'allowed_group':group in allowed_group and family_ok,
                'same_metric_family_as_question':explicit_family,
                'supported_filters':isinstance(proposed_filters,dict) and
                (not ad_question or not proposed_filters or proposed_filters==filters) and
                all(k in DIMENSIONS and isinstance(v,str) and v in values[k] and
                    filters.get(k,v)==v and (v in text or filters.get(k)==v)
                    for k,v in proposed_filters.items()) if isinstance(proposed_filters,dict) else False}
        valid=all(checks.values())
        if valid:
            spec={'metric':metric,'period':period or out.get('period'),
                  'filters':{**rules['filters'],**proposed_filters},'group_by':group,
                  'top_n':max(1,min(10,out.get('top_n',3))) if type(out.get('top_n')) is int else 3}
            return spec,{**response,'source':'validated_model','rule_spec':rules,
                         'validation':checks}
    return rules,{**response,'source':'rules','rule_spec':rules,
                  'validation':checks,'fallback_reason':(
                      '模型提议未通过：'+', '.join(key for key,passed in checks.items() if not passed)
                      if checks else '模型未返回可校验的查询计划')}


def _fmt(value, metric):
    if value is None:return '无有效分母'
    if metric=='ad_roas':return f'{value:.2f}'
    return f'¥{value/100:,.2f}' if metric in MONEY_METRICS else str(value)


def _aggregate(rows, metric):
    if metric=='paid_orders':return len({r['id'] for r in rows})
    return sum(r[FIELDS[metric]] for r in rows)


def is_footfall_question(text):
    subject = ('客流','进店','到店人','客人')
    future = ('预测','预估','预计','接下来','下一小时','未来','会有','还会','何时是高峰','什么时候是高峰','还来','待会','等会','晚点','会不会')
    return any(word in text for word in subject) and any(word in text for word in future)


def _footfall_answer(c, scenario, text, as_of):
    spec={'metric':'footfall_forecast','period':'next_hour','filters':{},'group_by':None}
    response={'query_spec':spec,'decision':{'source':'rules','status':'not_needed'},'trace':[]}
    if any(word in text for word in ('明天','明日','后天','后日','下周','下个月','本周','全天','两小时','2小时','1天后','几个小时')):
        return {**response,'status':'unsupported','answer':'目前支持从看板回放时点起的未来一小时到店客流。'}
    replay_minute=int(setting(c,'minute'))
    minute=int(as_of) if as_of is not None else replay_minute
    if not 480<=minute<=replay_minute:
        raise ValueError('快照时点不合法')
    runner=ToolRunner(c,scenario,minute)
    result=runner.call('get_footfall_forecast')
    response['trace']=runner.trace
    if 'error' in result:
        return {**response,'status':'unavailable','answer':'客流来源暂不可用，请稍后重试。'}
    if result['status']!='ok':
        return {**response,'status':'no_data','answer':result['message'],'data':result}

    def slot(start,end):
        return f'{start//60:02d}:{start%60:02d}–{end//60:02d}:{end%60:02d}'

    bounds=result['history_range']
    peak=result['peak']
    text_out=(f"预计 {slot(*result['window'])} 到店约 {result['expected']} 人次。"
              f"参考最近 {len(result['sample_days'])} 个同星期的同时段，历史范围 {bounds[0]}–{bounds[1]} 人次。"
              f"客流预计在 {slot(peak['start'],peak['end'])} 较集中。")
    if result['adjustment_pct']:
        direction='上调' if result['adjustment_pct']>0 else '下调'
        text_out+=f"根据最近完整一小时的进店记录，较历史基准{direction} {abs(result['adjustment_pct']):g}%。"
    else:
        text_out+='本次采用历史同期基准。'
    if result['hints']:
        text_out+=' 已知提醒：'+'；'.join(item['text'] for item in result['hints'])+'。客流数值仍按计数记录估算。'
    text_out+=' '+result['advice']
    refs=[f'footfall:{day}:{result["window"][0]}-{result["window"][1]}' for day in result['sample_days']]
    return {**response,'status':'ok','answer':text_out,'source_refs':refs+[item['id'] for item in result['hints']],
            'data':result}


def answer(c, scenario, text, period=None, filters=None, as_of=None, case_id=None):
    if is_footfall_question(text):
        return _footfall_answer(c,scenario,text,as_of)
    filters=filters or {}
    if not isinstance(filters,dict) or set(filters)-set(DIMENSIONS) or any(not isinstance(v,str) for v in filters.values()):
        raise ValueError('事实查询范围不合法')
    filters={k:v for k,v in filters.items() if v and v!='全部'}
    spec,decision=plan(c,text,period,filters)
    if any(w in text for w in ('毛利','净利润','净利率','实物余量','库存还剩','外卖曝光','排队多少')):
        return {'status':'unsupported','answer':'现有来源没有足够数据按这个口径查询。',
                'query_spec':spec,'decision':decision,'trace':[]}
    if not spec['period']:
        return {'status':'awaiting_scope','answer':'要查哪个周期？请选择近一小时、今天、昨天、近7天或近28天。',
                'options':list(PERIODS),'query_spec':spec,'decision':decision,'trace':[]}
    if spec['period'] not in PERIODS:
        raise ValueError('查询周期不合法')
    minute=int(as_of or setting(c,'minute'))
    if not 480<=minute<=1439:raise ValueError('快照时点不合法')
    runner=ToolRunner(c,scenario,minute)
    metric=spec['metric'];group=spec['group_by'];source_refs=[]
    if metric=='events':
        result=runner.call('get_store_events',period=spec['period'])
        if 'error' in result:
            return {'status':'unavailable','answer':'经营事件来源暂不可用。','query_spec':spec,
                    'decision':decision,'trace':runner.trace}
        rows=[e for e in result.get('rows',[]) if e.get('aligned') and
              all(e.get({'category1':'category','channel':'channel'}.get(k),v) in (v,'全部')
                  for k,v in spec['filters'].items() if k in ('category1','channel'))]
        if not rows:
            text_out='当前来源没有检索到符合范围的经营事件记录；无记录不代表现场正常。'
            status='no_data'
        else:
            text_out='；'.join(f"{e['source']}记录：{e['payload'].get('fact',e['type'])}" for e in rows[:spec['top_n']])
            status='ok'
        source_refs=[e['id'] for e in rows[:spec['top_n']]]
        return {'status':status,'answer':text_out,'query_spec':spec,'decision':decision,
                'source_refs':source_refs,'trace':runner.trace}
    if metric.startswith('ad_'):
        if spec['filters']:
            return {'status':'unsupported','answer':'广告报表没有这些商品、品类或渠道与门店交易的完整关联，不能按该范围查询广告贡献。',
                    'query_spec':spec,'decision':decision,'trace':runner.trace}
        plans=[r[0] for r in c.execute('SELECT DISTINCT plan FROM ads')]
        creatives=[r[0] for r in c.execute('SELECT DISTINCT creative FROM ads')]
        plan_name=next((x for x in plans if x in text),None)
        creative_name=next((x for x in creatives if x in text),None)
        result=runner.call('get_ad_performance',period=spec['period'],plan=plan_name,creative=creative_name)
        if 'error' in result:
            return {'status':'unavailable','answer':'广告报表暂不可用，不能把缺失数据当作零。',
                    'query_spec':spec,'decision':decision,'trace':runner.trace}
        field={'ad_spend':'spend','ad_attributed_sales':'actual','ad_roas':'roas',
               'ad_impressions':'impressions','ad_clicks':'clicks'}[metric]
        dimension=group if group in ('plan','creative') else 'plan'
        rows=result['groups'][dimension]
        if not rows:
            return {'status':'no_data','answer':'该范围没有可用的完整小时广告记录。',
                    'query_spec':spec,'decision':decision,'trace':runner.trace}
        totals=result['groups']['plan']
        if metric=='ad_roas':
            spend=sum(r['spend'] for r in totals)
            value=sum(r['actual'] for r in totals)/spend if spend else None
        else:value=sum(r[field] for r in totals)
        ranked=sorted(rows,key=lambda r:r[field] if r[field] is not None else -1,reverse=True)[:spec['top_n']]
        detail='；'.join(f"{r['name']} {_fmt(r[field],metric)}" for r in ranked)
        caution=(' 平台归因售券额不等于门店收入；当前缺少该计划售券与门店核销订单的完整映射，无法换算广告带来的门店收入。'
                 if metric=='ad_attributed_sales' else '')
        return {'status':'ok' if rows else 'no_data',
                'answer':f"{PERIODS[spec['period']]}{plan_name or creative_name or '全部广告'}{METRICS[metric]} {_fmt(value,metric)}。"
                         +(f" {dimension=='plan' and '计划' or '素材'}：{detail}。" if group and detail else '')
                         +' 统计截至 '+f"{result['cutoff']//60:02d}:00，使用平台报表口径。"+caution,
                'query_spec':{**spec,'ad_plan':plan_name,'ad_creative':creative_name},'decision':decision,
                'source_refs':[f"ads:{scenario}:{spec['period']}:{plan_name or creative_name or 'all'}"],
                'trace':runner.trace,'data':{'actual':value,'rows':ranked}}
    frozen=None
    if case_id:
        saved=c.execute('SELECT context_key,payload FROM analysis_ledger WHERE case_id=?',(case_id,)).fetchone()
        if saved and json.loads(saved['context_key'])==[scenario,spec['period'],minute]:
            frozen=json.loads(zlib.decompress(saved['payload']))
    sales=runner.call('query_sales',period=spec['period'],filters=spec['filters'], frozen=frozen) if frozen else runner.call(
        'query_sales',period=spec['period'],filters=spec['filters'])
    if 'error' in sales:
        return {'status':'unavailable','answer':'销售数据查询失败，请稍后重试。',
                'query_spec':spec,'decision':decision,'trace':runner.trace}
    if frozen:
        sales={**sales,'snapshot_id':sales['snapshot_id']+':'+hashlib.sha256(dump(frozen).encode()).hexdigest()[:12]}
        current=frozen[0]
        baseline=frozen[1][sales['scope']['samples'].index(sales['baseline_dates'])] if sales['baseline_dates'] else []
    else:
        current=ledger(c,scenario,sales['scope']['current'],sales['scope']['start'],sales['scope']['end'],
                       sales['watermark'],spec['period'])
        baseline=ledger(c,scenario,sales['baseline_dates'],sales['scope']['start'],sales['scope']['end'],
                        minute,spec['period']) if sales['baseline_dates'] else []
    def take(rows):
        return [r for r in rows if all(r[k]==v for k,v in spec['filters'].items())]
    current,baseline=take(current),take(baseline)
    actual=_aggregate(current,metric);base=_aggregate(baseline,metric)
    if sales['quality']!='ok':
        status='partial';prefix='来源尚未齐全，以下仅为当前已知数据：'
    else:
        status='ok';prefix=''
    if not current and not baseline and status=='ok':
        status='no_data'
        answer_text='该范围在当前和可比基线均无交易，无法据此判断变化；请核对筛选条件。'
    else:
        label=' / '.join(spec['filters'].values()) or '全店'
        answer_text=f"{prefix}{PERIODS[spec['period']]}{label}{METRICS[metric]} {_fmt(actual,metric)}"
        if sales['quality']=='ok':
            answer_text+=f"，较可比基线 {'+' if actual-base>=0 else '−'}{_fmt(abs(actual-base),metric)}"
        answer_text+='。'
    ranked=[]
    if group and group in DIMENSIONS and status!='no_data':
        bins=defaultdict(lambda:[[],[]])
        for side,rows in enumerate((current,baseline)):
            for row in rows:bins[row[group]][side].append(row)
        ranked=[{'name':name,'actual':_aggregate(a,metric),'baseline':_aggregate(b,metric),
                 'delta':_aggregate(a,metric)-_aggregate(b,metric)}
                for name,(a,b) in bins.items()]
        by_delta=sales['quality']=='ok' and any(w in text for w in ('变化','贡献','上涨','下降','增长','减少','涨跌'))
        ranked.sort(key=lambda r:abs(r['delta']) if by_delta else r['actual'],reverse=True)
        top=ranked[:spec['top_n']]
        if top:
            answer_text+=' '+DIMENSIONS[group]+'：'+'；'.join(
                f"{r['name']} {_fmt(r['delta'] if by_delta else r['actual'],metric)}" for r in top)+'。'
            if metric=='paid_orders' and group in ('product','category1','category2'):
                answer_text+=' 多商品订单可进入多个切片，订单数不能跨切片相加。'
    source_refs=[f"sales:{sales['snapshot_id']}"]
    return {'status':status,'answer':answer_text,'query_spec':spec,'decision':decision,
            'source_refs':source_refs,'trace':runner.trace,
            'data':{'actual':actual,'baseline':base,'rows':ranked[:spec['top_n']],
                    'quality':sales['quality'],'snapshot_id':sales['snapshot_id']}}
