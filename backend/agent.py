import json,uuid
from datetime import datetime,timedelta,date,timezone
from .db import TODAY,setting,dump
from .tools import ToolRunner,query_sales,memories,DIMENSIONS,PERIODS
from .skills import CATALOG
from .model_gateway import invoke,plan_tools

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
        if not sk or e['type']=='calendar':continue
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
        elif e['type']=='peer':status='hypothesis';reason='同行走势只提供外部参照，不能单独证明本店下降原因。'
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

def poll(c,scenario,request_key,trigger='manual'):
    existing=c.execute('SELECT payload FROM runs WHERE request_key=?',(request_key,)).fetchone()
    if existing:return json.loads(existing[0])
    minute=int(setting(c,'minute'));runner=ToolRunner(c,scenario,minute);s=runner.call('query_sales',period='hour')
    if 'error' in s:status='unavailable';title='交易工具暂时不可用'
    elif s['quality']!='ok':status='unavailable';title='数据待同步，暂停经营判断'
    elif s['pct'] is None or abs(s['pct'])<.2 or abs(s['delta'])<10000:status='stable';title='平稳'
    else:status='low' if s['delta']<0 else 'high';title=f"近一小时销售额{'偏低' if s['delta']<0 else '偏高'} {abs(s['pct'])*100:.1f}%"
    groups=important(s) if status in ('low','high') else []
    explanations=[];ad_groups=[]
    if status in ('low','high'):
        inside=runner.call('get_store_events',period='hour');outside=runner.call('get_category_signals',period='hour')
        explanations,_=assess(s,inside.get('rows',[])+outside.get('rows',[]),CATALOG)
        explanations=[x for x in explanations if x['status']!='refuted']
        ads=runner.call('get_ad_performance',period='today')
        ad_groups=[{'key':k,'label':'广告'+('计划' if k=='plan' else '素材'),'rows':[r for r in rows if r['score'] is not None and abs(r['score'])>=.2 and abs(r['delta'])>=8000]} for k,rows in ads.get('groups',{}).items()]
        ad_groups=[g for g in ad_groups if g['rows']]
    from .proactive import scan
    scanner=scan(c,scenario,minute,s,runner) if 'error' not in s else {'stage':'scanner','quality':'tool_failed','candidates':[],'checks':[],'rejected':[]}
    if status=='stable' and scanner['candidates']:status='attention';title='发现值得关注的经营变化'
    previous=c.execute("SELECT payload FROM runs WHERE kind='poll' AND scenario=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(scenario,)).fetchone()
    old=json.loads(previous[0]) if previous else None;merged=old and old.get('snapshot')==s.get('snapshot_id') and old.get('title')==title
    result={'id':uid('poll'),'kind':'poll','scenario':scenario,'trigger':trigger,'created_at':now(),'status':status,'title':title,'snapshot':s.get('snapshot_id'),'groups':groups,'explanations':explanations,'ad_groups':ad_groups,'merged':bool(merged),'sales':s,'trace':runner.trace,'scanner':scanner,'next_check_minutes':5}
    c.execute('INSERT INTO runs VALUES(?,?,?,?,?,?)',(result['id'],'poll',scenario,request_key,now(),dump(result)))
    from .chat import publish_poll
    dispatch=publish_poll(c,result)
    result['main_agent_trace']=dispatch
    if dispatch.get('rendered') and dispatch['selected_event_ids']:result['title']=dispatch['rendered']['title']
    c.execute('UPDATE runs SET payload=? WHERE id=?',(dump(result),result['id']))
    return result

def daily(c,scenario,period,request_key):
    from .daily_workflow import run_daily
    result=run_daily(c,scenario,period,request_key)
    if request_key.startswith('scheduled:'):
        from .chat import publish_daily
        publish_daily(c,result)
    return result

def parse_scope(question,period,filters):
    if period:return period,filters
    for words,value in [('昨天','yesterday'),('今日|今天','today'),('小时','hour'),('这周|本周|7天|七天','week'),('这月|本月|28天|月度','month')]:
        if any(w in question for w in words.split('|')):return value,filters
    return None,filters

def analyze(c,case):
    minute=case['as_of'];runner=ToolRunner(c,case['scenario'],minute);period=case['period'];filters=json.loads(case['filters']);nodes=[]
    if not period:return {'status':'awaiting_scope','question':'要分析哪个周期的销售额？','options':list(PERIODS),'nodes':[{'name':'绑定任务与范围','status':'awaiting_input'}],'trace':[],'model':invoke('intent',{'question':case['question']})}
    nodes.append({'name':'绑定任务、恢复上下文','status':'completed'})
    s=runner.call('query_sales',period=period,filters=filters)
    if 'error' in s or s.get('quality')!='ok':return {'status':'data_blocked','summary':'数据或基线尚不完整。先恢复来源，再判断经营变化。','sales':s,'nodes':nodes+[{'name':'数据质量门控','status':'degraded'}],'trace':runner.trace,'candidates':[],'actions':[]}
    symptom='drop' if s['delta']<0 else 'growth';recall=runner.call('find_similar_cases',symptom=symptom,category=filters.get('category1','全部'),exclude_source=case['id'])
    loaded=[runner.call('load_skill',name=x['name']) for x in CATALOG]
    nodes.append({'name':'召回经验、加载归因技能','status':'completed'})
    inside=runner.call('get_store_events',period=period);outside=runner.call('get_category_signals',period=period);funnel=runner.call('get_funnel',period=period);ads=runner.call('get_ad_performance',period=period)
    model_plan=plan_tools({'scope':s['scope'],'question':case['question'],'skill_catalog':loaded,'evidence':inside.get('rows',[])+outside.get('rows',[])},runner)
    nodes.append({'name':'执行工具与金额结构分解','status':'completed'})
    facts=inside.get('rows',[])+outside.get('rows',[])
    candidates,evidence=assess(s,facts,loaded)
    supported=[x for x in candidates if x['status']=='supported'];needs_supply=any(x['skill']=='supply' and x['status']=='hypothesis' for x in candidates)
    question='对应时段鲜果饮品是否确实缺料或停售？' if needs_supply else None
    if not supported and not question and s['delta']<0:question='对应时段是否有临时闭店、暂停接单或线下活动？'
    if any(e.get('type') in ('unknown','none','supply_clear') and e['aligned'] for e in evidence):question=None
    actions=[];seen=set()
    for x in supported:
        if x['skill'] in seen:continue
        seen.add(x['skill']);actions.append({'title':x['action'],'skill':x['skill'],'evidence_ids':x['evidence_ids'],'owner':'店主','due':'下一完整观察窗口前','success_metric':'核对同范围销售额、订单与退款变化；不以全店总额单独证明效果','stop_rule':'若时段不匹配、服务承载不足或成本未确认，停止扩大动作'})
    if not actions:actions=[{'title':'先核实高贡献商品和渠道在异动时段是否正常可售，再决定备料或投放调整','skill':'scope-quality','evidence_ids':[],'owner':'店主','due':'下一轮检查前','success_metric':'补齐一条可核验的现场事实','stop_rule':'证据不足时不据本轮下降直接削减备料或广告预算'}]
    if any(w in case['question'] for w in ['广告','投流','素材','计划']):actions.append({'title':next(s for s in CATALOG if s['name']=='advertising')['action'],'skill':'advertising','evidence_ids':[],'owner':'投放负责人','due':'下一次投放复盘','success_metric':'取得计划到购券、核销的映射与同口径表现','stop_rule':'映射缺失时不声称广告造成了门店金额变化'})
    if not supported and any(e['type'] in ('supply_clear','none') and e['aligned'] for e in evidence):
        actions[0]['title']='已记录现场核对结果，下一步检查同窗口渠道访问、实际优惠和成功退款；保留尚未确定的解释'
        actions[0]['success_metric']='补齐缺失的数据源，确认差额集中在订单数量还是每单净额，不重复询问已核对事实'
    nodes.append({'name':'核验解释、决定澄清或建议','status':'awaiting_input' if question else 'completed'})
    top=s['dimensions']['category1'][0] if s['dimensions']['category1'] else None
    summary=f"{PERIODS[period]}销售额 {money(s['actual'])}，较可比基线 {signed(s['delta'])}。"+(f"金额变化首先看{top['name']}（{signed(top['delta'])}）。" if top else '')
    summary+=f"找到 {len({x['skill'] for x in supported})} 类有当期证据支持的候选解释；这些解释可能重叠，暂不分摊因果损失金额。" if supported else '当前证据只够定位金额变化，尚不能确定经营主因。'
    if any(w in case['question'] for w in ['广告','投流','素材','计划']):summary+='广告售券与门店核销尚无映射，当前不能确认投流造成了多少门店收入变化。'
    nodes.append({'name':'保存版本、行动与可复用经验','status':'completed'})
    return {'status':'awaiting_input' if question else 'completed','summary':summary,'sales':s,'groups':important(s),'candidates':candidates,'question':question,'options':['确有缺料或停售','正常可售','记不清'] if needs_supply else ['有临时变化','无特别情况','记不清'],'actions':actions,'evidence':evidence,'ads':ads,'funnel':funnel,'memory_matches':recall,'skills':[s.get('name') for s in loaded],'nodes':nodes,'trace':runner.trace,'model':model_plan,'narrator':invoke('narrator',{'verified_numbers':s,'candidate_explanations':candidates,'evidence_ids':[e['id'] for e in evidence],'actions':actions}),'limitations':['规则编排运行；模型尚未接入','外部与经营数据均为模拟','主次候选按证据等级排序，不是因果置信概率']}

def save_revision(c,case):
    result=analyze(c,case);v=case['revision']+1;result.update({'case_id':case['id'],'version':v,'question_original':case['question'],'created_at':now()})
    c.execute('INSERT INTO revisions VALUES(?,?,?,?)',(case['id'],v,now(),dump(result)));c.execute('UPDATE cases SET revision=?,status=?,updated_at=? WHERE id=?',(v,result['status'],now(),case['id']))
    # 行动与诊断版本绑定，旧行动保留并标记待复核。
    c.execute("UPDATE actions SET status='review' WHERE case_id=? AND status='pending'",(case['id'],))
    for a in result.get('actions',[]):c.execute('INSERT INTO actions(id,case_id,revision,title,owner,due,status,success_metric,stop_rule) VALUES(?,?,?,?,?,?,?,?,?)',(uid('act'),case['id'],v,a['title'],a['owner'],a['due'],'pending',a['success_metric'],a['stop_rule']))
    if result['status'] in ('completed','awaiting_input'):
        key='mem:'+case['id'];old=c.execute('SELECT * FROM memories WHERE id=?',(key,)).fetchone()
        if old:c.execute('INSERT OR IGNORE INTO memory_versions VALUES(?,?,?)',(key,old['version'],dump(dict(old))))
        content=dump({'summary':result['summary'],'candidates':result['candidates'],'verification':'待复核','lesson':'复用取证路径，不能将历史原因当作本期事实','source_revision':v})
        c.execute('INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET content=excluded.content,version=excluded.version,status=CASE WHEN memories.status IN (\'archived\',\'retracted\') THEN memories.status ELSE \'tentative\' END',(key,'diagnosis','归因经验 · '+case['question'][:35],case['scenario'],json.loads(case['filters']).get('category1','全部'),'drop' if result['sales']['delta']<0 else 'growth',content,case['id'],'tentative',TODAY,(date.fromisoformat(TODAY)+timedelta(days=30)).isoformat(),old['version']+1 if old else 1))
    audit(c,'case',case['id'],'revision',{'version':v,'status':result['status']});return result
