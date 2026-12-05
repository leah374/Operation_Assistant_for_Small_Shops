"""Build structured facts and candidate actions for each proactive scan."""
from collections import defaultdict
from .db import TODAY
from .tools import ledger,scope

def _candidate(kind,key,headline,metric,action,question,source_ids,score,unit=None):
    operation={'product_growth':('prepare_batch_checklist','生成下一高峰的小批量备料核对清单'),
               'category_growth':('prepare_category_checklist','生成该品类的可售和产能核对清单'),
               'product_decline':('prepare_availability_checklist','生成商品可售和渠道排查清单'),
               'category_decline':('prepare_category_checklist','生成品类可售和渠道排查清单'),
               'ingredient_velocity':('prepare_restock_checklist','根据你确认的实物余量生成补料核对清单'),
               'ad_plan_surge':('prepare_ad_review','生成计划与门店核销的复核清单'),
               'ad_plan_efficiency':('prepare_ad_review','生成投放异常复核清单')}[kind]
    return {'id':kind+':'+key,'kind':kind,'entity':key,'headline':headline,'metric':metric,
            'action':action,'question':question,'source_ids':source_ids,'priority':round(score,3),
            'severity':'high' if score>=2 else 'medium','unit':unit,
            'operation_offer':{'type':operation[0],'label':operation[1],
                               'requires_owner_confirmation':True,'mode':'draft_only','execution_available':False},
            'claim_level':'measured_change' if kind!='ingredient_velocity' else 'estimated_usage'}

def scan(c,scenario,minute,sales,runner):
    """Use the same hour and shared baseline selected by query_sales. No stock level is inferred."""
    trace={'stage':'scanner','window':sales.get('scope'),'quality':sales.get('quality'),'checks':[],
           'candidates':[],'rejected':[],'source':'order lines + recipe quantities + platform ad report'}
    if sales.get('quality')!='ok':
        trace['checks'].append({'rule':'data_gate','passed':False,'reason':'销售数据或基线未完整'})
        return trace
    trace['checks'].append({'rule':'data_gate','passed':True,'baseline_dates':sales['baseline_dates']})
    f=scope('hour',minute)
    current=ledger(c,scenario,f['current'],f['start'],f['end'],minute,'hour')
    baseline=ledger(c,scenario,sales['baseline_dates'],f['start'],f['end'],minute,'hour') if sales['baseline_dates'] else []
    units=defaultdict(lambda:{'actual':0,'baseline':0})
    for side,rows in [('actual',current),('baseline',baseline)]:
        for line in rows:
            units[('product',line['product'])][side]+=line['qty']
            units[('category1',line['category1'])][side]+=line['qty']
    events=[]
    from .merchandising import launch_breaks
    structural_branches=launch_breaks(c,sales['baseline_dates'])
    for dimension,threshold,rate,limit in [('product',3000,.35,2),('category1',8000,.25,2)]:
        accepted={'growth':0,'decline':0}
        for row in sorted(sales['dimensions'][dimension],key=lambda x:abs(x['delta']),reverse=True):
            if dimension=='product' and row['name'] in structural_branches:
                continue
            direction='growth' if row['delta']>0 else 'decline'
            relative=abs(row['delta'])/row['baseline'] if row['baseline']>0 else None
            if abs(row['delta'])<threshold or relative is None or relative<rate or (direction=='growth' and row['actual']<5000) or (direction=='decline' and row['baseline']<5000) or accepted[direction]>=limit:
                continue
            kind=('product_' if dimension=='product' else 'category_')+direction
            label='商品' if dimension=='product' else '品类'
            action=('先核对未来一小时订单与可售量，按出杯能力小批量预备原料；观察下一完整窗口，不自动采购。' if direction=='growth'
                    else '先核对是否缺料、停售、接单暂停或履约延迟，再比较同窗口渠道和订单；未确认前不推断单一原因。')
            question=(f"「{row['name']}」目前的可售原料和出杯能力够下一小时吗？" if direction=='growth'
                      else f"「{row['name']}」过去一小时是否正常可售和接单？")
            events.append(_candidate(kind,row['name'],f"过去1小时{label}「{row['name']}」销售额{'增长' if direction=='growth' else '下降'}",
                {'actual_fen':row['actual'],'baseline_fen':row['baseline'],'delta_fen':row['delta'],
                 'change_rate':relative if direction=='growth' else -relative,'revenue_contribution':row['score'],'window_minutes':60,
                 'sold_units':units[(dimension,row['name'])]['actual'],
                 'baseline_sold_units':units[(dimension,row['name'])]['baseline']},
                action,question,
                [f"sales:{sales['snapshot_id']}:{dimension}:{row['name']}"],min(3,abs(row['delta'])/10000+relative),unit='销售额'))
            accepted[direction]+=1
    recipes=defaultdict(list)
    for r in c.execute('SELECT product_id,ingredient,amount,unit FROM recipe_ingredients'):
        recipes[r['product_id']].append(dict(r))
    uses=defaultdict(lambda:{'actual':0.,'baseline':0.,'products':set(),'unit':None})
    for side,rows in [('actual',current),('baseline',baseline)]:
        for line in rows:
            for recipe in recipes[line['product_id']]:
                item=uses[recipe['ingredient']];item[side]+=line['qty']*recipe['amount'];item['products'].add(line['product']);item['unit']=recipe['unit']
    for ingredient,item in sorted(uses.items(),key=lambda kv:kv[1]['actual']-kv[1]['baseline'],reverse=True):
        increase=item['actual']-item['baseline'];relative=increase/item['baseline'] if item['baseline'] else None
        if relative is None or relative<.35 or increase<(2 if item['unit']=='份' else 180):continue
        events.append(_candidate('ingredient_velocity',ingredient,f"「{ingredient}」估算消耗较同星期时段加快",
            {'estimated_used':round(item['actual'],1),'baseline_used':round(item['baseline'],1),
             'estimated_increase':round(increase,1),'change_rate':relative,'unit':item['unit'],
             'products':sorted(item['products']),'inventory_on_hand':None,'window_minutes':60},
            '核对实物余量和在途补货；若覆盖不了下一高峰，先备料或调整可售状态。账面消耗不能证明已经缺货。',
            f"现在「{ingredient}」实物余量和在途补货各有多少？",
            [f"recipe:{ingredient}",f"sales:{sales['snapshot_id']}:lines"],min(3,increase/(400 if item['unit']!='份' else 3)+relative),unit=item['unit']))
    ads=runner.call('get_ad_performance',period='today')
    trace['checks'].append({'rule':'ad_freshness','passed':'error' not in ads,'cutoff':ads.get('cutoff'),
                            'note':'仅完整小时；平台归因售券额与门店销售额分开'})
    for row in ads.get('groups',{}).get('plan',[]):
        if not row['spend'] or not row['baseline_spend']:continue
        base_roas=row['baseline']/row['baseline_spend'] if row['baseline_spend'] else None
        change=(row['roas']/base_roas-1) if base_roas else None
        if change is None:continue
        surge=row['delta']>=10000 and change>=.2
        weak=change<=-.25 and row['spend']>=3000
        if not (surge or weak):continue
        kind='ad_plan_surge' if surge else 'ad_plan_efficiency'
        text='平台归因售券额放大' if surge else '平台归因投产比下降'
        events.append(_candidate(kind,row['name'],f"广告计划「{row['name']}」{text}",
            {'attributed_sales_fen':row['actual'],'baseline_attributed_sales_fen':row['baseline'],
             'delta_fen':row['delta'],'spend_fen':row['spend'],'baseline_spend_fen':row['baseline_spend'],
             'roas':row['roas'],'baseline_roas':base_roas,'roas_change_rate':change,
             'cutoff_minute':ads['cutoff'],'mapped_to_store':False},
            '核查计划状态、素材及归因延迟，并确认门店核销与履约承载；拿到核销映射前不据此直接扩量或停投。',
            f"计划「{row['name']}」对应的核销和门店承载情况能确认吗？",
            [f"ads:{scenario}:{TODAY}:{row['name']}:{ads['cutoff']}"],min(3,abs(change)*3+abs(row['delta'])/30000),unit='广告归因售券额'))
    events.sort(key=lambda x:(x['severity']=='high',x['priority']),reverse=True)
    trace['candidates']=events
    trace['rejected'].append({'rule':'inventory_gate','reason':'未采集可信的实物余量；原料候选仅提示核对，不断言缺货'})
    return trace
