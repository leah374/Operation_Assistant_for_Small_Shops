"""Conversation is the product shell. Daily/case/memory are capabilities, not destinations."""
import json
from .db import TODAY,dump,setting

def stamp():
    from .agent import now
    return now()

def new_thread(c,scenario,title='经营对话'):
    from .agent import uid
    id=uid('chat');c.execute('INSERT INTO conversations VALUES(?,?,?,?,?,?)',(id,scenario,title,None,stamp(),stamp()))
    append(c,id,'assistant','welcome','我会围绕销售额涨跌帮你看变化、查原因、跟进建议。点击左侧数据可以带着范围提问，也可以直接告诉我今天店里发生了什么。',{})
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
    return {'thread':dict(t),'messages':messages}

def publish_poll(c,result):
    """Main-agent boundary: screen structured scanner output, then render and deliver. No data extraction here."""
    from datetime import datetime,timedelta
    from .model_gateway import invoke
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
    model=invoke('proactive_editor',{'candidate_events':candidates,'recent_deliveries':history[:8],
                                     'shop_context':{'scenario':result['scenario'],'snapshot':result['snapshot']}})
    trace={'stage':'main_agent_screen_and_render','input_event_ids':[e['id'] for e in candidates],
           'model':model,'policy':'规则兜底：同事件30分钟冷却、最多4类、保留原料和广告口径边界',
           'rejected':[],'selected_event_ids':[],'rendered':None,'delivered':False,'message_id':None}
    cutoff=datetime.fromisoformat(result['created_at'])-timedelta(minutes=30)
    recent={key for item in history if datetime.fromisoformat(item['created_at'])>=cutoff
            for key in item['payload'].get('selected_event_ids',[])}
    recent_kinds={key.split(':',1)[0] for key in recent}
    delivered_fingerprints={value for item in history for value in item['payload'].get('selected_event_fingerprints',[])}
    unchanged_batch=bool(candidates) and any(item['payload'].get('candidate_set_fingerprint')==candidate_set_fingerprint for item in history)
    chosen=[];kinds=set()
    for event in candidates:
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
            rendered={'title':result['title'],'body':'销售额有变化，建议打开同一时段的归因任务核对商品、渠道与现场事实。',
                      'actions':['核对异动时段的可售状态和成交渠道'],'question':None,'template':'overall_fallback_v1'}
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
    trace['message_id']=append(c,thread,'assistant','poll',rendered['title'],
        {'run_id':result['id'],'status':result['status'],'signature':':'.join(trace['selected_event_ids']) or result['status'],
         'pct':result.get('sales',{}).get('pct') or 0,'selected_event_ids':trace['selected_event_ids'],
         'selected_event_fingerprints':[fingerprint(e) for e in chosen],
         'candidate_set_fingerprint':candidate_set_fingerprint,
         'body':rendered['body'],'actions':rendered['actions'],'question':rendered['question'],
         'operation_offers':rendered.get('operation_offers',[]),
         'offer_question':rendered.get('offer_question')})
    trace['delivered']=True
    return trace

def publish_daily(c,result):
    append(c,current_thread(c,result['scenario']),'assistant','daily','打烊简报已整理好，可以查看原数据并补充明日安排。',{'run_id':result['id']})

def _case(c,id):
    r=c.execute('SELECT * FROM cases WHERE id=?',(id,)).fetchone()
    if not r:raise ValueError('诊断不存在')
    return dict(r)

def respond(c,scenario,data):
    from .agent import uid,parse_scope,save_revision,daily,audit
    from .server import add_fact
    from .tools import PERIODS,DIMENSIONS,memories
    thread=data.get('conversation_id') or current_thread(c,scenario)
    t=c.execute('SELECT * FROM conversations WHERE id=? AND scenario=?',(thread,scenario)).fetchone()
    if not t:raise ValueError('对话与当前门店情境不匹配，请刷新')
    text=str(data.get('text','')).strip();command=data.get('command','ask');context=data.get('context') or {}
    if len(text)>1500:raise ValueError('请将问题控制在1500字以内')
    if command=='ask':
        if not text:raise ValueError('请先输入经营问题')
        if any(w in text for w in ('晚报','日报','简报','天级汇总')):command='daily'
        elif any(w in text for w in ('经验','以前遇到','历史案例')):command='memory'
        elif text.startswith(('记住','记录','补充：','补充:')):command='fact_draft'
        elif t['active_case']:
            case=_case(c,t['active_case']);last=json.loads(c.execute('SELECT payload FROM revisions WHERE case_id=? ORDER BY version DESC LIMIT 1',(case['id'],)).fetchone()[0])
            p,_=parse_scope(text,None,{})
            if last['status']=='awaiting_scope' and p:command='scope';data={**data,'period':p,'case_id':case['id'],'expected_version':case['revision']}
            elif not context and last.get('question') and any(w in text for w in ('缺料','缺货','正常可售','记不清','不知道','没异常','无特别')):
                command='clarification_draft';data={**data,'case_id':case['id'],'expected_version':case['revision']}
            else:command='diagnose'
        else:command='diagnose'
    append(c,thread,'user','text',text or {'daily':'整理今天的经营晚报','memory':'查看可复用经验','recheck':'用新证据重新核验','reply':'补充现场事实','fact':'记录现场情况','scope':'确认分析周期','open_case':'查看来源诊断'}.get(command,'查销售额变化'),{'context':context})
    if command=='daily':
        period=data.get('period') or ('yesterday' if '昨天' in text or '昨日' in text else 'today')
        r=daily(c,scenario,period,'chat:daily:'+data['request_id']);append(c,thread,'assistant','daily','晚报已整理。先看金额变化，再补充当天现场事实。',{'run_id':r['id']})
    elif command=='daily_reply':
        from .daily_workflow import clarify
        row=c.execute('SELECT scenario FROM daily_report_versions WHERE id=?',(data.get('report_id'),)).fetchone()
        if not row or row['scenario']!=scenario:raise ValueError('简报不属于当前情境')
        r=clarify(c,data['report_id'],data.get('expected_version'),data.get('answer'),data.get('note',''),'chat:daily_reply:'+data['request_id'])
        append(c,thread,'assistant','daily','已按你的补充更新简报；今日交易快照保持同一版本。',{'run_id':r['id']})
    elif command=='memory':
        matches=memories(c,scenario,'any');append(c,thread,'assistant','memory','这些经验可以帮助确定先查什么。它们不会直接作为本次涨跌的证据。',{'ids':[m['id'] for m in matches['rows']]})
    elif command=='clarification_draft':
        append(c,thread,'assistant','clarification','收到你的补充。请核对它对应的时间和范围，再保存为本次诊断的事实。',{'case_id':data['case_id'],'version':data['expected_version'],'note':text})
    elif command=='fact_draft':
        append(c,thread,'assistant','fact_draft','我可以记下这条情况。请补齐或核对实际发生的时间、品类和渠道，避免下次用错范围。',{'note':text})
    elif command=='fact':
        fact=add_fact(c,data,scenario);audit(c,'conversation',thread,'owner_fact',fact)
        append(c,thread,'assistant','text','已保存现场原话、时段和影响范围，并沉淀为日常经营事实。它会参与下一次取证；记录事实不等于已证明销售影响。',{'fact_id':fact['id']})
        if data.get('report_period'):
            r=daily(c,scenario,data['report_period'],'chat:feedback:'+data['request_id']);append(c,thread,'assistant','daily','已把这条补充纳入晚报。',{'run_id':r['id']})
    elif command in ('diagnose','scope','reply','recheck','open_case'):
        if command=='diagnose':
            filters=context.get('filters',{});period,_=parse_scope(text,data.get('period') or context.get('period'),filters)
            if period and period not in PERIODS:raise ValueError('不支持的分析周期')
            if not isinstance(filters,dict) or set(filters)-set(DIMENSIONS) or any(not isinstance(v,str) for v in filters.values()):raise ValueError('切片维度无效')
            asof=int(context.get('as_of') or setting(c,'minute'))
            if not 480<=asof<=1439:raise ValueError('快照时点无效')
            id=uid('case');c.execute('INSERT INTO cases VALUES(?,?,?,?,?,?,?,?,?,?)',(id,scenario,text or '销售额为何变化',period,dump(filters),'created',0,stamp(),stamp(),asof))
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
                        c.execute("UPDATE onsite SET status='retracted',version=version+1 WHERE id=?",(fid,));c.execute("UPDATE memories SET status='retracted',version=version+1 WHERE source_id=?",(fid,))
                fact=add_fact(c,data,scenario,case);audit(c,'case',case['id'],'owner_fact',fact)
            if command=='open_case':r=json.loads(c.execute('SELECT payload FROM revisions WHERE case_id=? ORDER BY version DESC LIMIT 1',(case['id'],)).fetchone()[0])
            else:r=save_revision(c,_case(c,case['id']))
        c.execute('UPDATE conversations SET active_case=? WHERE id=?',(r['case_id'],thread))
        append(c,thread,'assistant','diagnosis',r.get('summary') or r.get('question','正在核验'),{'case_id':r['case_id'],'version':r['version']})
    else:raise ValueError('未支持的助手操作')
    return read_thread(c,thread)
