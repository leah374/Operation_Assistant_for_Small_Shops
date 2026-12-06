"""Closing report workflow: immutable evidence, deterministic numbers, one optional model call."""
import json,time
from datetime import date,timedelta
from .db import TODAY,setting,dump
from .daily_tools import DailyTools
from .daily_data import schedule
from .bailian import compose,configuration


def money(n):return f'¥{n/100:,.2f}'


def node_result(name,value):
    if name=='调取次日经营目标与跟进事项':
        profile=value.get('profile') or {}
        matches={key:[{'id':row['id'],'title':row.get('title'),'version':row.get('version')}
                      for row in value.get(key,[])] for key in ('policies','facts','experiences','followups')}
        return {'store_profile':{'name':profile.get('name'),'opens':profile.get('opens'),
                                 'closes':profile.get('closes')},'matches':matches,
                'reason':'目标日期与情境下没有匹配的经营记忆' if not any(matches.values()) else None}
    if name=='获取全店销售额并核对水位':
        sales=value['sales']
        return {'quality':value['quality'],'status_note':value['status_note'],
                'sales':{key:sales.get(key) for key in ('actual','baseline','delta','pct','orders','aov','refund')},
                'source_watermarks':value['source_watermarks']}
    if name=='拆解核心金额贡献':
        return {'top':value.get('top',[]),'denominator_delta_fen':value.get('denominator_delta_fen'),
                'warning':value.get('warning'),'reason':value.get('reason')}
    if name=='整合今日经营与店主事实':
        return {'events':value['events'],'source_note':value['source_note'],'unknowns':value['unknowns'],
                'ads_status':value['ads'].get('status')}
    if name=='获取明日已知计划和履约安排':
        return {key:value.get(key) for key in ('planned_operations','campaign_schedule',
                'supply_commitments','preorder_commitments','owner_clarification','note') if key in value}
    if name=='读取明日天气、日历和商圈来源快照':
        return {'events':value['events'],'sources':value['sources'],'note':value['note']}
    if name=='计算同口径基线与回测经验范围':
        return {key:value.get(key) for key in ('status','method_version','target_date','point_fen',
                'low_fen','high_fen','backtest','limitations','text')}
    if name=='筛选事实、形成建议并校验模型输出':
        return {'editor_mode':value['editor_mode'],'model_status':value['model']['status'],
                'selected':value['selected'],'rendered_text':value['rendered_text'],
                'question':value['question']}
    return value


def build_catalog(result):
    s=result['sales'];ops=result['operations'];external=result['external'];forecast=result['forecast']
    catalog={'overall':[],'contributions':[],'tomorrow':[],'actions':[]}
    def fact(section,id,text,refs):catalog[section].append({'id':id,'text':text,'evidence_refs':refs})
    refs={x['kind']:x['id'] for x in result['evidence_links']}
    fact('overall','total',f"{result['business_date']}门店净销售额{money(s['actual'])}；{result['quality_note']}。",[refs['daily_sales']])
    if result['quality']=='ok':
        fact('overall','comparison',f"较同星期可比基线{money(s['baseline'])}，{'增加' if s['delta']>=0 else '减少'}{money(abs(s['delta']))}（{s['pct']*100:+.1f}%）。",[refs['daily_sales']])
    fact('overall','orders',f"成交{s['orders']}单，每单净额{money(round(s['aov']))}；已知成功退款{money(s['refund'])}。",[refs['daily_sales']])
    for i,row in enumerate(result['contributors']['top']):
        share=f"，在该维度的净变化贡献{row['score']*100:+.1f}%" if row['score'] is not None else ''
        fact('contributions',f'contribution_{i}',f"{row['label']} · {row['name']}：{'增加' if row['delta']>=0 else '减少'}{money(abs(row['delta']))}{share}。",[refs['daily_contributors']])
    for i,row in enumerate([r for r in result['events'].get('rows',[]) if r.get('aligned')][:2]):
        fact('contributions',f'context_{i}','同期经营记录：'+row['payload']['fact']+'；只作核对线索，未分摊因果金额。',[refs['daily_internal']])
    for row in ops['supply_commitments']:
        state={'awaiting_confirmation':'到货时间待确认','delayed':'店主确认补货需要延期，按实际可售调整备料',
               'confirmed':'计划已确认，仍需验收到货'}.get(row['status'],'状态待核实')
        fact('tomorrow',row['id'],row['payload']['fact']+'；'+state+'。',[refs['tomorrow_operations']])
    for row in ops['campaign_schedule']:
        fact('tomorrow',row['id'],row['payload']['fact']+'；活动增量未知，不推算固定增长。',[refs['tomorrow_operations']])
    for row in external['events']:
        fact('tomorrow',row['id'],row['payload']['fact']+'（模拟来源，'+row['published_at'][11:16]+'发布）。',[refs['tomorrow_external']])
    fact('tomorrow','forecast',forecast['text'],[refs['revenue_forecast']])
    missing=[r['kind'] for r in external['sources'] if r['status']=='missing']
    if missing:fact('tomorrow','external_missing','商圈或竞品来源未覆盖的部分保持未知，未查到信息不能证明没有活动。',[refs['tomorrow_external']])
    reservations=ops['preorder_commitments']
    if reservations:
        units=sum(r['units'] for r in reservations if r['status']=='confirmed')
        fact('tomorrow','preorders',f'明日已有{units}份履约预约，单独核对备料；提前支付金额不重复增加明日销售额。',[refs['tomorrow_operations']])
    fact('actions','verify_supply','营业前核对实物余量与补货到店时间，按已确认履约预约小批量备料；有缺口再调整可售状态。',[refs['tomorrow_operations']])
    if any(e['kind']=='weather' and e['payload'].get('rain_probability',0)>=.5 for e in external['events']):
        fact('actions','weather_check','明日11:00前复查天气和到店/外卖接单；若实际降雨，再根据订单变化调整分批制作节奏。',[refs['tomorrow_external']])
    fact('actions','review_revenue','明日午高峰结束后核对同窗口销售额、订单与退款；若来源延迟，先补数据再调整经营动作。',[refs['daily_sales']])
    unconfirmed=next((r for r in ops['supply_commitments'] if r['status']=='awaiting_confirmation'),None)
    if unconfirmed:
        question={'id':'confirm_supply','target_id':unconfirmed['id'],'target_date':result['target_date'],
                  'text':f"明日{unconfirmed['due_minute']//60:02d}:{unconfirmed['due_minute']%60:02d}前，「{unconfirmed['ingredient']}」补货能确认到店吗？",
                  'options':['可以确认','需要延期','记不清 / 暂不确认'],'evidence_refs':[refs['tomorrow_operations']]}
    else:
        question={'id':'confirm_operations','target_id':None,'target_date':result['target_date'],
                  'text':'明天是否还有未记录的临时闭店、停售或团单安排？',
                  'options':['无额外安排','有变化，补充说明','记不清 / 跳过'],'evidence_refs':[refs['tomorrow_operations']]}
    return catalog,question


def render(result,use_model):
    catalog,question=build_catalog(result)
    default={'overall_ids':[x['id'] for x in catalog['overall']],
             'contribution_ids':[x['id'] for x in catalog['contributions'][:4]],
             'tomorrow_ids':['forecast']+[x['id'] for x in catalog['tomorrow'] if x['id']!='forecast'][:4],
             'action_ids':[x['id'] for x in catalog['actions'][:3]],'clarification_id':question['id']}
    model=compose({'catalog':catalog,'question_id':question['id'],'scope':result['context']}) if use_model else {
        **configuration(),'status':'disabled','attempts':0,'output':None}
    out=model.get('output');errors=[]
    if model['status']=='ok':
        for field,section,limit in [('overall_ids','overall',3),('contribution_ids','contributions',4),('tomorrow_ids','tomorrow',5),('action_ids','actions',3)]:
            ids=out.get(field) if isinstance(out,dict) else None
            valid={f['id'] for f in catalog[section]}
            if not isinstance(ids,list) or any(not isinstance(i,str) or i not in valid for i in ids) or len(ids)>limit or len(set(ids))!=len(ids) or (valid and not ids):errors.append(field)
        if not isinstance(out,dict) or out.get('clarification_id')!=question['id']:errors.append('clarification_id')
        if isinstance(out,dict) and 'total' not in (out.get('overall_ids') or []):errors.append('total_required')
        if catalog['contributions'] and isinstance(out,dict) and not any(i.startswith('contribution_') for i in (out.get('contribution_ids') or [])):errors.append('amount_contribution_required')
        if isinstance(out,dict) and (not isinstance(out.get('tomorrow_ids'),list) or 'forecast' not in out['tomorrow_ids']):errors.append('forecast_required')
        if errors:model={**model,'status':'validation_failed','validation_errors':errors}
    selection=out if model['status']=='ok' else default
    selected={}
    for field,section in [('overall_ids','overall'),('contribution_ids','contributions'),('tomorrow_ids','tomorrow'),('action_ids','actions')]:
        index={f['id']:f for f in catalog[section]};selected[section]=[index[i] for i in selection[field]]
    text='\n\n'.join([
        '1、整体销售额\n'+'\n'.join(f['text'] for f in selected['overall']),
        '2、核心贡献维度\n'+ ('\n'.join(f['text'] for f in selected['contributions']) or '当前未发现达到重要性阈值的金额切片，或数据不足。')+'\n跨维度贡献不能累加，不等于因果。',
        '3、明日重要事件、销售额预测与建议\n'+'\n'.join(f['text'] for f in selected['tomorrow'])+'\n建议：'+'；'.join(f['text'] for f in selected['actions']),
        '4、沟通和澄清\n'+question['text']])
    return {'model':model,'catalog':catalog,'selected':selected,'question_detail':question,'question':question['text'],
            'options':question['options'],'rendered_text':text,'editor_mode':'model_selection_verified_facts' if model['status']=='ok' else 'deterministic_fallback'}


def run_daily(c,scenario,period,request_key,use_model=None,parent=None,answer=None):
    from .agent import uid,now
    from .tools import ledger
    from .shop_memory import recall,recall_refs
    if period not in ('today','yesterday'):raise ValueError('日报仅支持今天或昨天')
    existing=c.execute('SELECT payload FROM runs WHERE request_key=?',(request_key,)).fetchone()
    if existing:return json.loads(existing[0])
    minute=int(setting(c,'minute'));rid=uid('daily');report_day=TODAY if period=='today' else (date.fromisoformat(TODAY)-timedelta(days=1)).isoformat()
    profile=dict(c.execute("SELECT * FROM store_profiles WHERE store_id='tea_001'").fetchone())
    # Runtime uses the fixed replay day; wall trigger does not silently replace the data date.
    context={'report_id':rid,'store_id':'tea_001','scenario':scenario,'business_date':report_day,
             'target_date':(date.fromisoformat(report_day)+timedelta(days=1)).isoformat(),'timezone':'Asia/Shanghai',
             'as_of':f'{TODAY}T{minute//60:02d}:{minute%60:02d}:00+08:00','minute':minute,'period':period,
             'metric_id':'store_net_sales_v1','profile':profile,'source_mode':'simulated'}
    tools=DailyTools(c,context);nodes=[]
    def node(name,fn=None):
        start=time.perf_counter();began=time.time_ns();value=fn() if fn else None
        nodes.append({'name':name,'status':'completed','elapsed_ms':round((time.perf_counter()-start)*1000,2),
                      'timing_ns':[began,time.time_ns()],
                      'output':node_result(name,value) if value is not None else {'context':context}})
        return value
    node('绑定营业日、观察时点和报告版本')
    memory=node('调取次日经营目标与跟进事项',lambda:recall(c,scenario,'daily',minute=minute,target_day=context['target_date']))
    if parent:
        # Reuse immutable transaction snapshot. Only planning nodes are recomputed after clarification.
        original=json.loads(c.execute('SELECT payload FROM daily_evidence WHERE id=?',(parent['id']+':daily_sales',)).fetchone()[0])
        eid=rid+':daily_sales';c.execute('INSERT INTO daily_evidence VALUES(?,?,?,?,?)',(eid,rid,'daily_sales','沿用前版交易快照',dump(original)))
        tools.evidence.append({'id':eid,'kind':'daily_sales','label':'沿用前版交易快照','url':'/daily-data.html?report_id='+rid+'&evidence_id='+eid})
        snap=original;node('沿用已固定的今日交易快照')
    else:snap=node('获取全店销售额并核对水位',lambda:tools.call('daily_sales'))
    sales=snap['sales'];contrib=node('拆解核心金额贡献',lambda:tools.call('daily_contributors',sales=sales))
    internal=node('整合今日经营与店主事实',lambda:tools.call('daily_internal'))
    operations=node('获取明日已知计划和履约安排',lambda:tools.call('tomorrow_operations'))
    if answer and parent:
        q=parent['question_detail'];target=q.get('target_id')
        for item in operations['supply_commitments']:
            if item['id']==target:item['status']={'可以确认':'confirmed','需要延期':'delayed'}.get(answer['answer'],'awaiting_confirmation')
        # Keep clarification as a separate owner statement, not a modified supplier record.
        operations['owner_clarification']=answer
        c.execute('UPDATE daily_evidence SET payload=? WHERE id=?',(dump(operations),rid+':tomorrow_operations'))
    external=node('读取明日天气、日历和商圈来源快照',lambda:tools.call('tomorrow_external'))
    forecast=node('计算同口径基线与回测经验范围',lambda:tools.call('revenue_forecast',quality=snap['quality'],operations=operations))
    if context['target_date']<=context['as_of'][:10] and forecast['status']=='baseline_with_range':
        forecast.update(status='historical_reference',text='目标日已经开始；以下仅为历史基线参考，非事前预测。'+forecast['text'])
        c.execute('UPDATE daily_evidence SET payload=? WHERE id=?',(dump(forecast),rid+':revenue_forecast'))
    family=parent['family_id'] if parent else uid('daily_family')
    version=1+(parent['version'] if parent else 0)
    result={'id':rid,'kind':'daily','family_id':family,'version':version,'parent_report_id':parent['id'] if parent else None,
            'scenario':scenario,'period':period,'business_date':report_day,'target_date':context['target_date'],
            'created_at':now(),'context':context,'quality':snap['quality'],'quality_note':snap['status_note'],
            'status':'completed' if snap['quality']=='ok' else 'provisional','sales':sales,
            'groups':[{'key':g['key'],'label':g['label'],'rows':g['important_rows']} for g in contrib['groups'] if g['important_rows']],
            'contributors':contrib,'events':internal['events'],'ads':internal['ads'],'operations':operations,
            'external':external,'forecast':forecast,'evidence_links':tools.evidence,'trace':tools.trace,'nodes':nodes,
            'memory_recall':recall_refs(memory),'store_goals':memory.get('policies',[]),
            'store_followups':memory.get('followups',[]),
            'simulated':True,'workflow_version':'closing_v1','workflow_trace_id':uid('wf')}
    if answer:result['owner_answer']=answer
    editing=node('筛选事实、形成建议并校验模型输出',lambda:render(result,bool(schedule(c)['model_enabled']) if use_model is None else use_model))
    result.update(editing)
    if answer:
        result['rendered_text']+='\n\n店主补充：'+answer['answer']+'；'+answer['note']
        result['question']=None;result['options']=[];result['question_detail']={**result['question_detail'],'resolved':True}
    node('保存简报、证据快照和版本')
    result['evidence_links'].append({'id':rid+':ledger','kind':'ledger','label':'冻结交易行（原始订单明细）',
                                   'url':'/daily-data.html?report_id='+rid+'&evidence_id='+rid+':ledger'})
    c.execute('INSERT INTO daily_report_versions VALUES(?,?,?,?,?,?,?)',(rid,family,scenario,report_day,version,result['created_at'],dump(result)))
    c.execute('INSERT INTO runs VALUES(?,?,?,?,?,?)',(rid,'daily',scenario,request_key,result['created_at'],dump(result)))
    # Store a frozen ledger for a clickable original-data dashboard. It is never sent to the model.
    rows=ledger(c,scenario,sales['scope']['current'],sales['scope']['start'],sales['scope']['end'],minute,period)
    if parent:
        old=c.execute('SELECT payload FROM daily_evidence WHERE id=?',(parent['id']+':ledger',)).fetchone()
        if old:rows=json.loads(old[0])['rows']
    c.execute('INSERT INTO daily_evidence VALUES(?,?,?,?,?)',(rid+':ledger',rid,'ledger','冻结交易行（不上传模型）',dump({'rows':rows})))
    return result


def clarify(c,report_id,expected_version,answer,note,request_key):
    from .agent import uid,now
    row=c.execute('SELECT payload FROM daily_report_versions WHERE id=?',(report_id,)).fetchone()
    if not row:raise ValueError('简报不存在')
    parent=json.loads(row[0]);latest=c.execute('SELECT MAX(version) FROM daily_report_versions WHERE family_id=?',(parent['family_id'],)).fetchone()[0]
    if expected_version!=latest or parent['version']!=latest:raise ValueError('简报已有新版本，请在最新版本补充')
    if parent.get('owner_answer'):raise ValueError('该澄清已回答，可开启新的事实记录')
    if answer not in parent['options']:raise ValueError('请选择该简报提供的回答')
    note=str(note).strip()[:1000]
    if ('延期' in answer or '有变化' in answer) and not note:raise ValueError('请补充受影响时间或具体安排')
    value={'id':uid('clarify'),'answer':answer,'note':note,'target_date':parent['target_date'],
           'question':parent['question_detail'],'source':'owner','known_at':now()}
    c.execute('INSERT INTO daily_clarifications VALUES(?,?,?,?,?,?,?)',
        (value['id'],report_id,parent['scenario'],answer,note,now(),dump(value)))
    # Do not run the model a second time just to acknowledge a fact; regenerate deterministic sections.
    return run_daily(c,parent['scenario'],parent['period'],request_key,use_model=False,parent=parent,answer=value)
