"""Conversation is the product shell. Daily/case/memory are capabilities, not destinations."""
import json
from time import time_ns
from .db import TODAY,dump,setting
from .external_feed import PUBLIC_SCOPE

def stamp():
    from .agent import now
    return now()

def new_thread(c,scenario,title='经营对话'):
    from .agent import uid
    id=uid('chat');c.execute('INSERT INTO conversations(id,scenario,title,active_case,created_at,updated_at) VALUES(?,?,?,?,?,?)',(id,scenario,title,None,stamp(),stamp()))
    welcome=('可以把想关注的网页发给我，也可以一起讨论新品、竞品和优惠活动。'
             if scenario==PUBLIC_SCOPE else
             '我会围绕销售额涨跌帮你看变化、查原因、跟进建议。点击左侧数据可以带着范围提问，也可以直接告诉我今天店里发生了什么。')
    append(c,id,'assistant','welcome',welcome,{})
    return id

def current_thread(c,scenario):
    r=c.execute('SELECT id FROM conversations WHERE scenario=? ORDER BY updated_at DESC,rowid DESC LIMIT 1',(scenario,)).fetchone()
    return r[0] if r else new_thread(c,scenario)

def append(c,thread,role,kind,text,payload):
    from .agent import uid
    id=uid('msg');c.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?)',(id,thread,role,kind,text,dump(payload),stamp()))
    c.execute('UPDATE conversations SET updated_at=? WHERE id=?',(stamp(),thread));return id

def read_thread(c,id):
    t=c.execute('SELECT * FROM conversations WHERE id=?',(id,)).fetchone()
    if not t:raise ValueError('对话不存在')
    messages=[]
    for row in c.execute('SELECT * FROM messages WHERE conversation_id=? ORDER BY rowid',(id,)):
        m=dict(row);p=json.loads(m['payload']);m['payload']=p
        if m['kind']=='diagnosis':
            r=c.execute('SELECT payload FROM revisions WHERE case_id=? AND version=?',(p['case_id'],p['version'])).fetchone()
            m['result']=json.loads(r[0]) if r else None
            case=c.execute('SELECT * FROM cases WHERE id=?',(p['case_id'],)).fetchone()
            m['case']=dict(case) if case else None
            m['actions']=[dict(a) for a in c.execute('SELECT * FROM actions WHERE case_id=? AND revision=?',(p['case_id'],p['version']))]
        elif m['kind'] in ('daily','poll'):
            r=c.execute('SELECT payload FROM runs WHERE id=?',(p['run_id'],)).fetchone();m['result']=json.loads(r[0]) if r else None
        messages.append(m)
    from .tasking import active
    return {'thread':dict(t),'messages':messages,'active_task':active(c,id)}

def publish_poll(c,result):
    """Main-agent boundary: screen structured scanner output, then render and deliver. No data extraction here."""
    from datetime import datetime,timedelta
    from .model_gateway import invoke
    from .shop_memory import recall,recall_refs
    def fingerprint(event):
        metric=event['metric'];kind=event['kind']
        fields=('actual_fen','baseline_fen') if kind in ('product_growth','category_growth','product_decline','category_decline') else (
            ('estimated_used','baseline_used') if kind=='ingredient_velocity' else
            ('attributed_sales_fen','baseline_attributed_sales_fen','spend_fen','cutoff_minute'))
        return json.dumps([event['id'],[metric.get(key) for key in fields]],ensure_ascii=False,separators=(',',':'))
    candidates=result.get('scanner',{}).get('candidates',[])
    candidate_set_fingerprint=json.dumps(sorted(fingerprint(e) for e in candidates),ensure_ascii=False,separators=(',',':'))
    history=[]
    for row in c.execute("""SELECT m.payload,m.created_at FROM messages m JOIN conversations t ON t.id=m.conversation_id
                            WHERE t.scenario=? AND m.kind='poll' ORDER BY m.rowid DESC LIMIT 30""",(result['scenario'],)):
        payload=json.loads(row['payload']);history.append({'payload':payload,'created_at':row['created_at']})
    unchanged_batch=bool(candidates) and any(item['payload'].get('candidate_set_fingerprint')==candidate_set_fingerprint for item in history)
    recent_delivery_context=[{'created_at':item['created_at'],'status':item['payload'].get('status'),
                              'selected_event_ids':item['payload'].get('selected_event_ids',[])} for item in history[:8]]
    likely_category=next((e['entity'] for e in candidates if e['kind'].startswith('category_')),None)
    memory_context=recall(c,result['scenario'],'proactive',minute=result['sales'].get('scope',{}).get('as_of',int(setting(c,'minute'))),
                          filters={'category1':likely_category} if likely_category else {})
    model=(invoke('proactive_editor',{'candidate_events':candidates,'recent_deliveries':recent_delivery_context,
                                     'shop_context':{'scenario':result['scenario'],'snapshot':result['snapshot'],
                                                     'store_profile':memory_context.get('profile'),
                                                     'preferences':memory_context.get('policies',[]),
                                                     'followups':memory_context.get('followups',[])}})
           if candidates and not unchanged_batch else {'status':'skipped','output':None})
    trace={'stage':'main_agent_screen_and_render','input_event_ids':[e['id'] for e in candidates],
           'input_events':candidates,'recent_deliveries':recent_delivery_context,
           'unchanged_batch':unchanged_batch,
           'model':model,'policy':{'version':'proactive_selection_v1','cooldown_minutes':30,
                                   'maximum_event_types':4,'same_fact_suppression':True,
                                   'inventory_rule':'配方消耗不等于实物库存',
                                   'advertising_rule':'广告平台归因售券额不等于门店收入'},
           'rejected':[],'selected_event_ids':[],'rendered':None,'delivered':False,'message_id':None,
           'memory_recall':recall_refs(memory_context)}
    cutoff=datetime.fromisoformat(result['created_at'])-timedelta(minutes=30)
    recent={key for item in history if datetime.fromisoformat(item['created_at'])>=cutoff
            for key in item['payload'].get('selected_event_ids',[])}
    recent_kinds={key.split(':',1)[0] for key in recent}
    delivered_fingerprints={value for item in history for value in item['payload'].get('selected_event_fingerprints',[])}
    requested=(model.get('output') or {}).get('selected_event_ids')
    available={event['id']:event for event in candidates}
    valid_selection=(model.get('status')=='ok' and isinstance(requested,list) and
                     0<len(requested)<=4 and all(isinstance(key,str) and key in available for key in requested)
                     and len(set(requested))==len(requested))
    ordered=[available[key] for key in requested] if valid_selection else candidates
    trace['selection_source']='validated_model' if valid_selection else 'rules'
    if valid_selection:
        trace['model_selected_event_ids']=requested
        trace['rejected'].extend({'event_id':e['id'],'reason':'模型未选入提醒'} for e in candidates
                                 if e['id'] not in requested)
    chosen=[];kinds=set()
    for event in ordered:
        if event['id'] in recent or event['kind'] in recent_kinds:
            trace['rejected'].append({'event_id':event['id'],'reason':'同类事件仍在30分钟冷却期'});continue
        if unchanged_batch:
            trace['rejected'].append({'event_id':event['id'],'reason':'候选集事实数据未更新，已提醒过'});continue
        if fingerprint(event) in delivered_fingerprints:
            trace['rejected'].append({'event_id':event['id'],'reason':'事实数据未更新，已提醒过'});continue
        if event['kind'] in kinds:
            trace['rejected'].append({'event_id':event['id'],'reason':'同类事件已保留更重要的一条'});continue
        if len(chosen)>=4:
            trace['rejected'].append({'event_id':event['id'],'reason':'本次触达最多保留4类事件'});continue
        chosen.append(event);kinds.add(event['kind'])
    trace['selected_event_ids']=[e['id'] for e in chosen]
    if not chosen:
        old=history[0]['payload'] if history else None
        if result['status']=='stable' and old and old.get('status') not in ('stable','unavailable'):
            rendered={'title':'过去1小时已回到平稳区间','body':'先观察下一完整窗口；先前提醒的执行效果仍需核对。',
                      'actions':[],'question':None,'template':'recovery_v1'}
        elif result['status'] in ('low','high','unavailable') and (not old or old.get('status')!=result['status']):
            unavailable=result['status']=='unavailable'
            rendered={'title':result['title'],
                      'body':'交易数据尚未补齐，恢复同步后再核对经营变化。' if unavailable else
                             '销售额有变化，可查看同一时段的商品、渠道与现场事实。',
                      'actions':[] if unavailable else ['核对异动时段的可售状态和成交渠道'],
                      'question':None,'template':'data_unavailable_v1' if unavailable else 'overall_fallback_v1'}
        else:
            trace['rejected'].append({'reason':'平稳或重复提醒，无新的可行动事件'});return trace
    else:
        bykind={e['kind']:e for e in chosen}
        product=bykind.get('product_growth') or bykind.get('product_decline')
        category=bykind.get('category_growth') or bykind.get('category_decline')
        if product and category and product['kind'].split('_')[1]==category['kind'].split('_')[1]:
            title=f"过去1小时「{product['entity']}」及「{category['entity']}」销售额{'增长较快' if product['kind'].endswith('growth') else '下降较多'}"
        else:title=chosen[0]['headline']
        lines=[]
        for e in chosen:
            m=e['metric']
            if e['kind'] in ('product_growth','category_growth','product_decline','category_decline'):
                lines.append(f"{e['entity']}：销售额较可比时段{'增加' if m['delta_fen']>=0 else '减少'}¥{abs(m['delta_fen'])/100:.2f}（{m['change_rate']*100:+.0f}%）。")
            elif e['kind']=='ingredient_velocity':
                lines.append(f"{e['entity']}：按配方估算近1小时消耗{m['estimated_used']:.0f}{m['unit']}，较可比时段快{m['change_rate']*100:.0f}%；尚无可信实物余量。")
            else:
                lines.append(f"广告计划{e['entity']}：平台归因投产比{m['roas']:.2f}，较可比变化{m['roas_change_rate']*100:+.0f}%；数据截至{m['cutoff_minute']//60:02d}:00，不能直接视为门店收入。")
        rendered={'title':title,'body':' '.join(lines),'actions':[e['action'] for e in chosen],
                  'question':next((e['question'] for e in chosen if e['kind']=='ingredient_velocity'),chosen[0]['question']),
                  'operation_offers':[e['operation_offer'] for e in chosen],
                  'offer_question':'需要我先生成核对清单，供你确认后使用吗？',
                  'template':'structured_business_alert_v1'}
    trace['rendered']=rendered
    thread=current_thread(c,result['scenario'])
    from . import tasking
    task_id=tasking.create(c,thread,result['scenario'],'proactive',rendered['title'],'hour',
                           source_id=result['id'],activate=False)
    tasking.update(c,task_id,status='awaiting_input' if rendered.get('question') else 'completed')
    trace['task_id']=task_id
    trace['message_id']=append(c,thread,'assistant','poll',rendered['title'],
        {'run_id':result['id'],'status':result['status'],'signature':':'.join(trace['selected_event_ids']) or result['status'],
         'task_id':task_id,
         'pct':result.get('sales',{}).get('pct') or 0,'selected_event_ids':trace['selected_event_ids'],
         'selected_event_fingerprints':[fingerprint(e) for e in chosen],
         'candidate_set_fingerprint':candidate_set_fingerprint,
         'body':rendered['body'],'actions':rendered['actions'],'question':rendered['question'],
         'operation_offers':rendered.get('operation_offers',[]),
         'offer_question':rendered.get('offer_question')})
    trace['delivered']=True
    return trace

def publish_daily(c,result):
    from . import tasking
    thread=current_thread(c,result['scenario'])
    task_id=tasking.create(c,thread,result['scenario'],'daily','打烊简报',result['period'],
                           source_id=result['family_id'],activate=False)
    tasking.update(c,task_id,status='awaiting_input' if result.get('question') else 'completed')
    append(c,thread,'assistant','daily','打烊简报已整理好，可以查看原数据并补充明日安排。',
           {'run_id':result['id'],'task_id':task_id})
    return task_id

def _case(c,id):
    r=c.execute('SELECT * FROM cases WHERE id=?',(id,)).fetchone()
    if not r:raise ValueError('诊断不存在')
    return dict(r)

def respond(c,scenario,data):
    from .agent import uid,parse_scope,save_revision,daily,audit
    from .server import add_fact
    from .tools import PERIODS,DIMENSIONS,ToolRunner
    from . import tasking,shop_memory
    from .fact_query import infer_filters,is_footfall_question
    from .merchandising import review_topics
    thread=data.get('conversation_id') or current_thread(c,scenario)
    t=c.execute('SELECT * FROM conversations WHERE id=? AND scenario=?',(thread,scenario)).fetchone()
    if not t:raise ValueError('对话与当前门店情境不匹配，请刷新')
    text=str(data.get('text','')).strip();command=data.get('command','ask');context=data.get('context') or {}
    if len(text)>1500:raise ValueError('请将问题控制在1500字以内')
    if not isinstance(context,dict) or not isinstance(context.get('filters',{}),dict):
        raise ValueError('查询范围无效')
    from . import wind_advice
    active=tasking.active(c,thread)
    topic=context.get('wind_topic') if command=='wind_advice' else None
    if command=='ask' and (scenario==PUBLIC_SCOPE or context.get('wind_workspace') is True):
        topic=wind_advice.topic_for(text)
        if wind_advice.source_intent(text,active):
            command='wind_sources'
        elif topic:
            command='wind_advice'
        elif active and active['kind']=='wind_advice' and text and not any(word in text for word in
                ('销售额多少','实际销量','真实销量','打开原文','查询','归因','晚报','日报','预测客流',
                 '生鲜乳行情','校园演出','流行语','昆曲')):
            command='wind_advice';topic=active['source_id']
    if command in ('wind_sources','wind_advice'):
        return wind_advice.handle(c,thread,scenario,command,text,topic,active,shortcut_title=data.get('shortcut_title'))
    if command=='wind_search':
        result=data.get('wind_results')
        if not isinstance(result,dict):
            raise ValueError('这次搜索没有返回资料')
        task_id=tasking.create(c,thread,scenario,'fact_query','查找每日经营风向 · '+result['query'])
        tasking.update(c,task_id,status='completed')
        refs=[item['id'] for item in result['items']]
        tasking.event(c,task_id,'wind_search',{'query':result['query'],'source_refs':refs,'status':result['status'],
                                            'provider':result.get('provider')})
        append(c,thread,'user','text',text or '查找 '+result['query'],{'task_id':task_id})
        message=('找到 '+str(len(refs))+' 条相关信号，可选一条加入今天的板块。' if refs else
                 '这次没有找到匹配资料。可以试试商品、品牌或地点名称。')
        if result['status']=='unavailable':
            message+=' 外部检索暂不可用，已检查现有资料。'
        if result['status']=='sources_only':
            message+=' 已搜索接入的公开来源和已收录资料。'
        append(c,thread,'assistant','fact_query',message,{'task_id':task_id,'result':{
            'status':'ok','query_spec':{'metric':'wind_search','period':'today','filters':{}},
            'source_refs':refs,'data':result,'trace':[{'tool':'wind_search','arguments':{'query':result['query']},
                'status':result['status'],'result':{'rows':result['items'],'source_refs':refs,
                                                  'provider':result.get('provider')}}]}})
        return read_thread(c,thread)
    if scenario==PUBLIC_SCOPE:
        if command not in ('ask','external_brief','resume_task'):
            raise ValueError('校园公开资料仅支持来源查询与经营准备')
        if command=='ask':
            if not text:raise ValueError('请先输入经营问题')
            from .external_feed import public_briefing
            from .wind_preferences import followed
            items=[*followed(c),*public_briefing()['items']]
            named=next((item for item in items if item['title'] in text),None)
            scopes={'供应链':'public:mixue-chain','生鲜乳':'public:milk-nov3','流行语':'public:catchphrases-2026',
                    '昆曲':'public:kunqu-dec6','逆水寒':'public:chagee-nishuihan-dec4',
                    '瑞幸':'public:luckin-yunnan-nov23','品牌三季报':'public:chagee-q3-nov30',
                    '头部品牌':'public:chagee-nishuihan-dec4','品牌上新':'public:chagee-nishuihan-dec4',
                    '竞品':'public:nearby-chagee','热饮':'public:winter-tea-nov'}
            source=(named or {}).get('id') or next((id for key,id in scopes.items() if key in text),None)
            follow=any(word in text for word in ('这条','这个','怎么准备','怎么做','需要核对'))
            if not source and follow:
                source=(active or {}).get('source_id')
            if source and not any(word in text for word in ('实际销量','真实销量','销售额多少','真实采购价','具体供货商')):
                command='external_brief';context={**context,'external_id':source}
            else:
                append(c,thread,'user','text',text,{})
                append(c,thread,'assistant','text','这里可查核过的校园动态、消费与供应链资料。该门店的交易、采购价和实际供应商未接入。可以点信息卡问经营准备，或把想关注的网页发给我。',{})
                return read_thread(c,thread)
    if command=='resume_task':
        task=c.execute('SELECT * FROM tasks WHERE id=? AND conversation_id=?',(data.get('task_id'),thread)).fetchone()
        if not task:raise ValueError('任务不属于当前对话')
        c.execute('UPDATE conversations SET active_task=?,active_case=?,updated_at=? WHERE id=?',
                  (task['id'],task['case_id'],stamp(),thread))
        tasking.event(c,task['id'],'resumed',{})
        return read_thread(c,thread)
    if command=='poll_draft':
        msg=c.execute("SELECT payload FROM messages WHERE id=? AND conversation_id=? AND kind='poll'",
                      (data.get('message_id'),thread)).fetchone()
        if not msg:raise ValueError('提醒不属于当前对话')
        source=json.loads(msg[0]);event_id=data.get('event_id')
        raw=c.execute("SELECT payload FROM runs WHERE id=? AND scenario=? AND kind='poll'",
                      (source['run_id'],scenario)).fetchone()
        if not raw or event_id not in source.get('selected_event_ids',[]):
            raise ValueError('这条提醒没有该项建议')
        run=json.loads(raw[0])
        event_data=next((e for e in run['scanner']['candidates'] if e['id']==event_id),None)
        if not event_data:raise ValueError('提醒候选已经不可用')
        task_id=source.get('task_id')
        offer=event_data['operation_offer']
        user_id=append(c,thread,'user','text',text or '请生成核对清单',{'task_id':task_id})
        draft={'task_id':task_id,'title':offer['label'],'entity':event_data['entity'],
               'actions':[event_data['action'],event_data['question']],
               'source_refs':event_data['source_ids'],'run_id':run['id']}
        append(c,thread,'assistant','checklist_draft',offer['label'],draft)
        if task_id:tasking.event(c,task_id,'draft_created',{'event_id':event_id,'message_id':user_id})
        return read_thread(c,thread)
    current=tasking.active(c,thread)
    routing=None
    memory_draft=shop_memory.draft_from_text(text) if command=='ask' else None
    if memory_draft:
        command='memory_draft'
    if command=='ask':
        if not text:raise ValueError('请先输入经营问题')
        if any(w in text for w in ('晚报','日报','简报','天级汇总')):command='daily'
        elif is_footfall_question(text):
            command='fact_query'
            routing={'route':'fact_query','same_task':False,'decision_source':'rules'}
        elif (any(w in text for w in ('经验','以前遇到','历史案例','经营记忆'))
              and not any(w in text for w in tasking.CAUSE_WORDS)):command='memory'
        elif text.startswith(('记住','记录','补充：','补充:')):command='fact_draft'
        elif review_topics(text):
            command='diagnose'
            filters=infer_filters(c,text,context.get('filters',{}))
            indicated,_=parse_scope(text,data.get('period') or context.get('period'),filters)
            routing={'route':'attribution','same_task':False,'decision_source':'rules',
                     'period':indicated or 'month','filters':filters}
        elif t['active_case'] and (not current or current['case_id']==t['active_case']):
            case=_case(c,t['active_case']);last=json.loads(c.execute('SELECT payload FROM revisions WHERE case_id=? ORDER BY version DESC LIMIT 1',(case['id'],)).fetchone()[0])
            p,_=parse_scope(text,None,{})
            if last['status']=='awaiting_scope' and p and text.rstrip('。！!?？') in tasking.PERIOD_ANSWERS:
                command='scope';data={**data,'period':p,'case_id':case['id'],'expected_version':case['revision']}
            elif not context and last.get('question') and not any(w in text for w in ('多少','为什么','原因','排名','哪个','哪些')) and any(w in text for w in (
                    '缺料','缺货','正常可售','暂停接单','关了接单','正常接单','记不清','不知道','没异常','无特别')):
                command='clarification_draft';data={**data,'case_id':case['id'],'expected_version':case['revision']}
        if command=='ask':
            ad_fact=any(w in text.casefold() for w in ('广告','投流','售券额','roas','roi'))
            scoped_context={**context,'filters':(context.get('filters',{}) if ad_fact else
                                                  infer_filters(c,text,context.get('filters',{})))}
            period,_=parse_scope(text,data.get('period') or context.get('period'),scoped_context['filters'])
            route_started=time_ns()
            routing=tasking.route(c,text,thread,scoped_context,period)
            routing['timing_ns']=[route_started,time_ns()]
            command='fact_query' if routing['route']=='fact_query' else 'diagnose'
    user_message=append(c,thread,'user','text',text or {'daily':'整理今天的经营晚报','memory':'查看可复用经验','recheck':'用新证据重新核验','reply':'补充现场事实','fact':'记录现场情况','scope':'确认分析周期','open_case':'查看来源诊断'}.get(command,'查销售额变化'),{'context':context,'routing':routing})
    if command=='daily':
        period=data.get('period') or ('yesterday' if '昨天' in text or '昨日' in text else 'today')
        r=daily(c,scenario,period,'chat:daily:'+data['request_id'])
        task_id=tasking.create(c,thread,scenario,'daily',text or '打烊简报',period,source_id=r['family_id'])
        tasking.update(c,task_id,status='awaiting_input' if r.get('question') else 'completed')
        tasking.link_message(c,user_message,task_id)
        append(c,thread,'assistant','daily','晚报已整理。先看金额变化，再补充当天现场事实。',{'run_id':r['id'],'task_id':task_id})
    elif command=='daily_reply':
        from .daily_workflow import clarify
        row=c.execute('SELECT scenario FROM daily_report_versions WHERE id=?',(data.get('report_id'),)).fetchone()
        if not row or row['scenario']!=scenario:raise ValueError('简报不属于当前情境')
        r=clarify(c,data['report_id'],data.get('expected_version'),data.get('answer'),data.get('note',''),'chat:daily_reply:'+data['request_id'])
        task=c.execute("SELECT id FROM tasks WHERE conversation_id=? AND source_id=? AND kind='daily' ORDER BY rowid DESC LIMIT 1",(thread,r['family_id'])).fetchone()
        task_id=task[0] if task else tasking.create(c,thread,scenario,'daily','打烊简报',r['period'],source_id=r['family_id'])
        tasking.link_message(c,user_message,task_id)
        tasking.update(c,task_id,status='awaiting_input' if r.get('question') else 'completed')
        tasking.event(c,task_id,'clarified',{'report_id':r['id'],'version':r['version']})
        append(c,thread,'assistant','daily','已按你的补充更新简报；今日交易快照保持同一版本。',{'run_id':r['id'],'task_id':task_id})
    elif command=='external_brief':
        runner=ToolRunner(c,scenario,int(setting(c,'minute')))
        result=runner.call('get_external_evidence',source_id=context.get('external_id'))
        item=result.get('item')
        if not item:raise ValueError('这条信息在当前情境和回放时点不可用')
        if (item.get('origin')=='public') != (scenario==PUBLIC_SCOPE):
            raise ValueError('请在对应的资料工作区查看这条信息')
        task_id=tasking.create(c,thread,scenario,'fact_query',item['title'],source_id=item['id'])
        tasking.update(c,task_id,status='completed')
        tasking.link_message(c,user_message,task_id)
        tasking.event(c,task_id,'fact_result',{'source_refs':[item['id']],'status':'ok'})
        answer=f"{item['fact']} 建议：{item['advice']} 可以继续观察{item['check']}。"
        if item.get('origin')=='public':
            answer='按公开来源核对：'+answer
        append(c,thread,'assistant','fact_query',answer,
               {'task_id':task_id,'result':{'status':'ok','query_spec':{'metric':'external_brief','period':'today','filters':{}},
                                            'source_refs':[item['id']],'data':item,'trace':runner.trace}})
    elif command=='memory_draft':
        append(c,thread,'assistant','memory_draft','请确认标题、适用范围和有效期，我会把它保存到经营记忆。',
               memory_draft)
    elif command=='memory':
        rows=[m for m in shop_memory.list_memories(c,scenario)
              if m['status'] in shop_memory.ACTIVE_STATES and m['valid_from']<=TODAY<=m['valid_until']]
        append(c,thread,'assistant','memory','这里可以查看有效的现场事实、归因经验、目标、偏好和跟进事项。',
               {'ids':[m['id'] for m in rows]})
    elif command=='clarification_draft':
        task_id=current['id'] if current else None
        if task_id:tasking.link_message(c,user_message,task_id)
        append(c,thread,'assistant','clarification','收到你的补充。请核对它对应的时间和范围，再保存为本次诊断的事实。',{'case_id':data['case_id'],'version':data['expected_version'],'note':text,'task_id':task_id})
    elif command=='fact_draft':
        append(c,thread,'assistant','fact_draft','我可以记下这条情况。请补齐或核对实际发生的时间、品类和渠道，避免下次用错范围。',{'note':text})
    elif command=='fact':
        source_id=data.get('source_task_id')
        if source_id and not c.execute("SELECT 1 FROM tasks WHERE id=? AND conversation_id=? AND kind='proactive'",(source_id,thread)).fetchone():
            raise ValueError('提醒不属于当前对话')
        fact=add_fact(c,data,scenario);audit(c,'conversation',thread,'owner_fact',fact)
        if source_id:
            tasking.link_message(c,user_message,source_id)
            tasking.event(c,source_id,'owner_fact',{'fact_id':fact['id']})
            tasking.update(c,source_id,status='completed')
        append(c,thread,'assistant','text','已保存现场原话、时段和影响范围，并沉淀为日常经营事实。它会参与下一次取证；记录事实不等于已证明销售影响。',{'fact_id':fact['id'],'task_id':source_id})
        if data.get('report_period'):
            r=daily(c,scenario,data['report_period'],'chat:feedback:'+data['request_id']);append(c,thread,'assistant','daily','已把这条补充纳入晚报。',{'run_id':r['id']})
    elif command=='fact_query':
        from .fact_query import answer
        explicit_task=data.get('task_id')
        if explicit_task:
            saved=c.execute("SELECT * FROM tasks WHERE id=? AND conversation_id=? AND kind='fact_query' AND status='awaiting_input'",(explicit_task,thread)).fetchone()
            if not saved:raise ValueError('这条事实查询已经处理或不属于当前对话')
            current=dict(saved)
        task_id=(routing or {}).get('task_id') or explicit_task
        resuming_scope=bool(explicit_task or (routing or {}).get('decision_source')=='scope_reply')
        text_for_query=current['subject'] if resuming_scope else text
        period=(routing or {}).get('period') or data.get('period') or context.get('period')
        filters=json.loads(current['filters']) if resuming_scope else (routing or {}).get('filters') or context.get('filters',{})
        follow_case=current['case_id'] if task_id and current['kind']=='attribution' else None
        asof=_case(c,follow_case)['as_of'] if follow_case else context.get('as_of')
        result=answer(c,scenario,text_for_query,period,filters,asof,case_id=follow_case)
        if not task_id:
            task_id=tasking.create(c,thread,scenario,'fact_query',text_for_query,period,filters)
        tasking.link_message(c,user_message,task_id)
        if not current or current['id']!=task_id or current['kind']=='fact_query':
            tasking.update(c,task_id,status='awaiting_input' if result['status']=='awaiting_scope' else 'completed',
                           period=result['query_spec']['period'],filters=result['query_spec']['filters'])
            c.execute('UPDATE conversations SET active_task=? WHERE id=?',(task_id,thread))
        tasking.event(c,task_id,'fact_result',{'query_spec':result['query_spec'],'status':result['status'],
                                                'source_refs':result.get('source_refs',[]),'decision':result['decision']})
        append(c,thread,'assistant','fact_query',result['answer'],
               {'task_id':task_id,'result':result,'routing':routing})
    elif command in ('diagnose','scope','reply','recheck','open_case'):
        if command=='diagnose':
            filters=(routing or {}).get('filters') or context.get('filters',{})
            period,_=parse_scope(text,(routing or {}).get('period') or data.get('period') or context.get('period'),filters)
            if period and period not in PERIODS:raise ValueError('不支持的分析周期')
            if not isinstance(filters,dict) or set(filters)-set(DIMENSIONS) or any(not isinstance(v,str) for v in filters.values()):raise ValueError('切片维度无效')
            asof=int(context.get('as_of') or setting(c,'minute'))
            if not 480<=asof<=1439:raise ValueError('快照时点无效')
            current=tasking.active(c,thread)
            task_id=(routing or {}).get('task_id')
            if task_id and current and current['id']==task_id and current['case_id']:
                id=current['case_id']
                case=_case(c,id)
                if (routing or {}).get('decision_source')=='scope_completion':
                    c.execute('UPDATE cases SET period=?,filters=? WHERE id=?',
                              (period,dump(filters),id))
                    case=_case(c,id)
                    r=save_revision(c,case)
                else:
                    r=save_revision(c,case,followup=text)
            else:
                id=uid('case');c.execute('INSERT INTO cases VALUES(?,?,?,?,?,?,?,?,?,?)',(id,scenario,text or '销售额为何变化',period,dump(filters),'created',0,stamp(),stamp(),asof))
                source_task=data.get('source_task_id')
                if source_task and not c.execute("SELECT 1 FROM tasks WHERE id=? AND conversation_id=?",(source_task,thread)).fetchone():
                    raise ValueError('来源任务不属于当前对话')
                task_id=tasking.create(c,thread,scenario,'attribution',text or '销售额归因',period,filters,
                                       case_id=id,source_id=source_task)
                if context.get('external_id'):
                    from .external_feed import find_item
                    item=find_item(c,scenario,min(asof,int(setting(c,'minute'))),context['external_id'])
                    if not item or asof>int(setting(c,'minute')):
                        raise ValueError('选中的外部信息在当前回放时点不可用')
                    c.execute('INSERT INTO case_external_refs VALUES(?,?,?)',(id,item['id'],dump(item)))
                case=_case(c,id);r=save_revision(c,case)
            if t['title']=='经营对话':c.execute('UPDATE conversations SET title=? WHERE id=?',((text or '销售额归因')[:24],thread))
        else:
            case=_case(c,data.get('case_id') or t['active_case'])
            if case['scenario']!=scenario:raise ValueError('诊断与当前情境不一致')
            if command in ('reply','scope') and data.get('expected_version')!=case['revision']:raise ValueError('诊断已有新版本，请在最新消息继续')
            if command=='scope':
                if data.get('period') not in PERIODS:raise ValueError('请选择分析周期')
                c.execute('UPDATE cases SET period=? WHERE id=?',(data['period'],case['id']))
            elif command=='reply':
                # 更正同一范围同类事实；其它供给、服务或活动事实继续保留。
                for row in c.execute("SELECT payload FROM audit WHERE entity='case' AND entity_id=? AND action='owner_fact'",(case['id'],)).fetchall():
                    fid=json.loads(row[0])['id'];old=c.execute('SELECT * FROM onsite WHERE id=?',(fid,)).fetchone();family={'supply','supply_clear','unknown'}
                    if old and (old['type']==data.get('type') or old['type'] in family and data.get('type') in family) and old['day']==data.get('day',TODAY) and data.get('category','全部') in ('全部',old['category']) and data.get('channel','全部') in ('全部',old['channel']):
                        c.execute("UPDATE onsite SET status='retracted',version=version+1 WHERE id=?",(fid,))
                        shop_memory.update_fact_record(c,fid,retracted=True)
                fact=add_fact(c,data,scenario,case);audit(c,'case',case['id'],'owner_fact',fact)
            if command=='open_case':r=json.loads(c.execute('SELECT payload FROM revisions WHERE case_id=? ORDER BY version DESC LIMIT 1',(case['id'],)).fetchone()[0])
            else:
                case=_case(c,case['id']);r=save_revision(c,case)
            known=c.execute('SELECT id FROM tasks WHERE case_id=? AND conversation_id=? ORDER BY rowid DESC LIMIT 1',(case['id'],thread)).fetchone()
            task_id=known[0] if known else tasking.create(c,thread,scenario,'attribution',case['question'],case['period'],json.loads(case['filters']),case_id=case['id'])
        tasking.link_message(c,user_message,task_id)
        tasking.update(c,task_id,status='awaiting_input' if r['status'] in ('awaiting_input','awaiting_scope') else 'completed',
                       case_id=r['case_id'],period=case['period'] if command!='diagnose' else period,
                       filters=json.loads(case['filters']) if command=='diagnose' else None)
        tasking.event(c,task_id,'diagnosis_revision',{'case_id':r['case_id'],'version':r['version'],'status':r['status'],
                                                       'snapshot_id':r.get('investigation',{}).get('snapshot_id'),
                                                       'attribution_assessment':r.get('investigation',{}).get('synthesis',{}).get('assessment'),
                                                       'routing':routing,
                                                       'memory_recall':r.get('memory_recall',{}),
                                                       'knowledge_refs':[card['id'] for card in r.get('knowledge_matches',[])]})
        c.execute('UPDATE conversations SET active_case=? WHERE id=?',(r['case_id'],thread))
        c.execute('UPDATE conversations SET active_task=? WHERE id=?',(task_id,thread))
        append(c,thread,'assistant','diagnosis',r.get('summary') or r.get('question','正在核验'),
               {'case_id':r['case_id'],'version':r['version'],'task_id':task_id,'routing':routing,
                'dispatch_command':command,'reply_started_ns':time_ns()})
    else:raise ValueError('未支持的助手操作')
    return read_thread(c,thread)
