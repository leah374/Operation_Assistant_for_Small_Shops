import json,uuid
from datetime import datetime,timedelta,date,timezone
from time import time_ns
from .db import TODAY,setting,dump
from .tools import ToolRunner,query_sales,memories,DIMENSIONS,PERIODS
from .skills import LEGACY_CATALOG
from .model_gateway import invoke

def now():return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec='seconds')
def uid(prefix):return prefix+'_'+uuid.uuid4().hex[:12]
def money(n):return f'¥{n/100:,.2f}'
def signed(n):return ('+' if n>=0 else '−')+money(abs(n))
def audit(c,entity,id,action,payload):c.execute('INSERT INTO audit(at,entity,entity_id,action,payload) VALUES(?,?,?,?,?)',(now(),entity,id,action,dump(payload)))

def important(s):
    if s['quality']!='ok':return []
    return [{'key':k,'label':DIMENSIONS[k],'rows':[r for r in rows if r['score'] is not None and abs(r['score'])>=.2 and abs(r['delta'])>=8000]} for k,rows in s['dimensions'].items() if any(r['score'] is not None and abs(r['score'])>=.2 and abs(r['delta'])>=8000 for r in rows)]

def assess(s,facts,skills):
    """Evidence-first triage. A matched event is a candidate, never an estimated causal loss."""
    candidates=[];evidence=[];filters=s['filters']
    for e in facts:
        if filters.get('category1') and e.get('category') not in ('全部',filters['category1']):continue
        if filters.get('channel') and e.get('channel') not in ('全部',filters['channel']):continue
        if e.get('category','全部')!='全部' and e['category'] not in {r['name'] for r in s['dimensions']['category1']}:continue
        if e.get('channel','全部')!='全部' and e['channel'] not in {r['name'] for r in s['dimensions']['channel']}:continue
        evidence.append(e)
        sk=next((sk for sk in skills if e['type'] in sk.get('types',[])),None)
        if not sk or e['type']=='calendar' and not e['payload'].get('event'):continue
        affected=s['delta'];label='当前范围'
        for key,field in [('category1','category'),('channel','channel')]:
            if e.get(field,'全部')!='全部':
                row=next((r for r in s['dimensions'][key] if r['name']==e[field]),None)
                affected=row['delta'] if row else 0;label=e[field]
        status='supported' if e['aligned'] and e['status'] in ('confirmed','active','resolved') else 'refuted' if not e['aligned'] else 'hypothesis'
        reason=f'{label}金额变化 {signed(affected)}，事件与观察窗重叠；支持候选解释，尚不能识别其因果增量。'
        if not e['aligned']:reason='事件与本次分析时段不重叠，不能解释此前变化。'
        elif abs(affected)<100:status='hypothesis';reason='对应范围未观察到明确金额变化，暂不提升为主要解释。'
        elif e['type']=='stock_warning':status='hypothesis';reason='仅有账面库存风险，不能确认当时实际缺料。'
        elif not e.get('region_match',True):status='refuted';reason='来源地域与门店商圈不一致。'
        elif e['type'] in ('peer','competitor','online','hotspot','consumption','season','audience'):
            status='hypothesis';reason='该外部信号提供同期参照，仍需本店证据验证作用机制。'
        elif e['type']=='supply_clear':status='refuted';reason='店主确认对应时段正常可售，供给假设降级。'
        elif affected>0 and e['type'] in ('supply','weather','channel_pause','service'):
            status='hypothesis';reason='对应范围仍增长，事件可能是抵消因素，不能解释净增长。'
        elif e['type']=='promotion' and affected<0:
            status='hypothesis';reason='活动覆盖时段仍下降，需核对优惠与订单变化，不能直接认为活动有效。'
        candidates.append({'skill':sk['name'],'title':sk['title'],'status':status,'fact':e['payload']['fact'],'evidence_ids':[e['id']],'reason':reason,'counterevidence':sk['counter'],'action':sk['action'],'affected_delta':affected,'scope':{'category':e.get('category'),'channel':e.get('channel'),'day':e['day'],'start':e['start_minute'],'end':e['end_minute']}})
    confirmations=[e for e in facts if e['type']=='supply' and e['aligned'] and e['status'] in ('active','resolved','confirmed')]
    for x in candidates:
        if x['skill']!='supply' or x['status']!='hypothesis':continue
        for e in confirmations:
            r=x['scope']
            if e['day']==r['day'] and e['category'] in ('全部',r['category']) and e['channel'] in ('全部',r['channel']) and e['start_minute']<=max(r['start'],s['scope']['start']) and e['end_minute']>=min(r['end'],s['scope']['end']):
                x['status']='supported';x['reason']='账面风险已由同范围店主事实补强，两条记录属于同一事件，不重复计算影响。';x['evidence_ids'].append(e['id'])
    clears=[e for e in facts if e['type']=='supply_clear' and e['aligned']]
    for x in candidates:
        if x['skill']!='supply' or x['status']!='hypothesis':continue
        for e in clears:
            r=x['scope']
            if e['day']==r['day'] and e['category'] in ('全部',r['category']) and e['channel'] in ('全部',r['channel']) and e['start_minute']<=max(r['start'],s['scope']['start']) and e['end_minute']>=min(r['end'],s['scope']['end']):
                x['status']='refuted';x['reason']='对应品类、渠道和时段已被店主的可售确认反证。';x['evidence_ids'].append(e['id'])
    candidates.sort(key=lambda x:({'supported':0,'hypothesis':1,'refuted':2}[x['status']],-abs(x['affected_delta'])))
    return candidates,evidence

def prepare_proactive_scan(c, scenario, minute):
    from .proactive import scan
    from .tools import sales_condition
    runner=ToolRunner(c,scenario,minute)
    sales=runner.call('query_sales',period='hour')
    status,title=sales_condition(sales)
    candidates=scan(c,scenario,minute,sales,runner) if 'error' not in sales else {
        'stage':'scanner','quality':'tool_failed','candidates':[],'checks':[],'rejected':[]}
    groups=important(sales) if status in ('low','high') else []
    if status=='stable' and candidates['candidates']:
        status,title='attention','发现值得关注的经营变化'
    return {'status':status,'title':title,'snapshot':sales.get('snapshot_id'),
            'groups':groups,'sales':sales,'trace':runner.trace,'scanner':candidates}


def poll(c, scenario, request_key, trigger='manual'):
    """Run the backend scan, then hand its structured result to the main agent."""
    existing=c.execute('SELECT payload FROM runs WHERE request_key=?',(request_key,)).fetchone()
    if existing:
        return json.loads(existing[0])
    minute=int(setting(c,'minute'))
    prepared=prepare_proactive_scan(c,scenario,minute)
    previous=c.execute("SELECT payload FROM runs WHERE kind='poll' AND scenario=? ORDER BY rowid DESC LIMIT 1",
                       (scenario,)).fetchone()
    previous=json.loads(previous[0]) if previous else {}
    merged=previous.get('snapshot')==prepared['snapshot'] and previous.get('title')==prepared['title']
    result={**prepared,'id':uid('poll'),'kind':'poll','scenario':scenario,'trigger':trigger,'created_at':now(),
            'merged':merged,'next_check_minutes':int(setting(c,'poll_interval_minutes')) if setting(c,'auto')=='true' else None}
    c.execute('INSERT INTO runs VALUES(?,?,?,?,?,?)',(result['id'],'poll',scenario,request_key,now(),dump(result)))
    from .chat import publish_poll
    result['main_agent_trace']=publish_poll(c,result)
    c.execute('UPDATE runs SET payload=? WHERE id=?',(dump(result),result['id']))
    return result


def daily(c,scenario,period,request_key):
    from .daily_workflow import run_daily
    result=run_daily(c,scenario,period,request_key)
    if request_key.startswith('scheduled:'):
        from .chat import publish_daily
        result['published_task_id']=publish_daily(c,result)
    return result

def parse_scope(question,period,filters):
    if period:return period,filters
    for words,value in [('昨天','yesterday'),('小时','hour'),('这周|本周|7天|七天','week'),('这月|本月|28天|月度','month'),('今日|今天','today')]:
        if any(w in question for w in words.split('|')):return value,filters
    return None,filters

def analyze(c,case, *, memory_context=None):
    from .attribution import Investigation
    return Investigation(c,case,memory_context=memory_context).run()


def save_revision(c,case,followup=None):
    analysis_case={**case,'question':case['question']+'\n续问：'+followup} if followup else case
    from .shop_memory import recall, record_diagnosis
    recall_started=time_ns()
    memory_context=recall(c,case['scenario'],'attribution',period=case['period'],minute=case['as_of'],
                          filters=json.loads(case['filters']),question=analysis_case['question'],exclude_case=case['id'])
    delegate_started=time_ns()
    result=analyze(c,analysis_case,memory_context=memory_context)
    result['execution_timing']={'memory_ns':[recall_started,delegate_started],
                                'attribution_ns':[delegate_started,time_ns()]}
    v=case['revision']+1
    result.update({'case_id':case['id'],'version':v,'question_original':case['question'],'created_at':now()})
    c.execute('INSERT INTO revisions VALUES(?,?,?,?)',(case['id'],v,now(),dump(result)));c.execute('UPDATE cases SET revision=?,status=?,updated_at=? WHERE id=?',(v,result['status'],now(),case['id']))
    # 行动与诊断版本绑定，旧行动保留并标记待复核。
    c.execute("UPDATE actions SET status='review' WHERE case_id=? AND status='pending'",(case['id'],))
    for a in result.get('actions',[]):c.execute('INSERT INTO actions(id,case_id,revision,title,owner,due,status,success_metric,stop_rule) VALUES(?,?,?,?,?,?,?,?,?)',(uid('act'),case['id'],v,a['title'],a['owner'],a['due'],'pending',a['success_metric'],a['stop_rule']))
    if result['status'] in ('completed','awaiting_input'):
        record_diagnosis(c,case,result)
    audit(c,'case',case['id'],'revision',{'version':v,'status':result['status']});return result
