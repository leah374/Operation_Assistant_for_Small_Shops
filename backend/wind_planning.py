"""Read-only planning tools for the four wind workspace shortcuts."""
import re
from decimal import Decimal

from .db import SCENARIOS


TOOLS = {
    'review_launch_reference': '用已有对照款和可比周期形成新品小样试验。',
    'compare_competitor_signals': '区分周边竞争和品牌上新，核对时间、地域、来源与限制。',
    'estimate_offer_budget': '复用历史活动对照，按明确的让利预算和单券补贴计算券量上限。',
    'compare_supplier_quotes': '列出可比较的采购条件，有实际报价才计算可用单位成本。',
}


def _number(text, pattern):
    values = re.findall(pattern,text)
    return Decimal(values[-1]) if values else None


def review_launch_reference(runner, question, sources):
    if runner.scenario not in SCENARIOS:
        return {'status':'needs_input','summary':'可用公开信号确定试做方向。请提供一款常售对照、手头原料和可接受的出杯时长。',
                'variables':['甜度','冷热','风味'],'required':['对照款','可用原料','可比时段']}
    from .merchandising import launched_products
    result=launched_products(runner.c,runner.scenario,'month',runner.minute)
    return {'status':result['status'],'summary':result['new_product_idea'],'period':'month',
            'references':[{key:row[key] for key in ('name','peer_name','complete_days','orders','recommendation')}
                          for row in result['rows']],
            'source_refs':result['source_refs']}


def compare_competitor_signals(runner, question, sources):
    if runner.scenario in SCENARIOS:
        from .attribution_sources import read_topic
        current=read_topic(runner.c,runner.scenario,runner.minute,'today','get_competitor_signals')
        overlaps=[row for row in current['context'] if row['region_match'] and row['time_relation']=='overlap']
        summary=('有重叠时段和地域的模拟记录。需再核对实际到手价和可比时段客流。'
                 if overlaps else '当前模拟资料未核对到时段与地域同时吻合的竞品动作。')
        return {'status':current['status'],'summary':summary,'source_refs':current['source_refs'],
                'observations':current['rows'],'context':current['context']}
    nearby=[item for item in sources if item['id']=='public:nearby-chagee']
    brand=[item for item in sources if item['id']!='public:nearby-chagee']
    summary=('周边门店先核对客源、到手价和活动时间；已收录的品牌动作可用来挑选值得小试的做法。'
             if nearby and brand else '资料覆盖有限，请补充具体门店、活动时段或品牌动作再做比较。')
    return {'status':'context_only' if sources else 'no_data','summary':summary,
            'nearby':[item['id'] for item in nearby],'brands':[item['id'] for item in brand],
            'checks':['商圈和客群交叠','生效时段','实际到手价','门店可比成交']}


def estimate_offer_budget(runner, question, sources):
    budget=_number(question,r'(?:让利预算|优惠预算|预算|总补贴|预算上限)[约为是：:\s]*(\d{1,7}(?:\.\d{1,2})?)\s*元')
    subsidy=_number(question,r'(?:每张券|单券|每单|每张)[可最多]*\s*(?:补贴|优惠|让利|减)[约为是：:\s]*(\d{1,6}(?:\.\d{1,2})?)\s*元')
    result={'status':'needs_input','summary':'确认总让利预算和每券由门店承担的补贴后，可算券量上限。',
            'required':['让利预算','单券门店补贴']}
    if budget is not None and subsidy is not None and subsidy>0:
        capacity=int(budget//subsidy)
        result.update(status='calculated',summary=f'按店主填写的预算和单券补贴，理论上限为 {capacity} 张；实际券量还要受备料和履约能力约束。',
                      budget_yuan=str(budget),subsidy_yuan=str(subsidy),max_vouchers=capacity,required=[])
    if runner.scenario in SCENARIOS:
        from .merchandising import promotion_review
        past=promotion_review(runner.c,runner.scenario,'month',runner.minute,question=question)
        result['history']={key:past[key] for key in ('status','finished','comparable_finished','goals_met','source_refs')}
    return result


def compare_supplier_quotes(runner, question, sources):
    by_option={}
    pattern=(r'(?:方案|供应商)([A-Za-z0-9甲乙丙丁]+)[\s，,：:]*'
             r'(?:到店)?总价(\d{1,7}(?:\.\d{1,2})?)元[\s，,]+'
             r'可用(\d{1,7}(?:\.\d{1,2})?)(公斤|千克|升|只|个)')
    for label,total,usable,unit in re.findall(pattern,question):
        if Decimal(usable)>0:
            by_option[label]={'option':label,'total_yuan':total,'usable_quantity':usable,
                              'unit':'公斤' if unit=='千克' else unit,
                              '_cost':Decimal(total)/Decimal(usable)}
    quotes=list(by_option.values())
    if len(quotes)>1 and len({row['unit'] for row in quotes})==1:
        quotes.sort(key=lambda row:row['_cost'])
        for row in quotes:
            row['unit_cost_yuan']=str(row.pop('_cost').quantize(Decimal('0.01')))
        return {'status':'calculated','summary':'已按同单位的可用成本排序。选试单前再核对规格、资质、退补条件、起订量和交期。',
                'quotes':quotes}
    return {'status':'needs_input','summary':'请提供同规格、同单位的到店总价与实际可用量。例如“方案A总价150元，可用10公斤”。',
            'required':['规格与单位','含税运的到店总价','实际可用量','起订量','交期','资质']}


RUNNERS={tool:globals()[tool] for tool in TOOLS}
