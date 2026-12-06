"""Durable, dependency-free OTLP/HTTP trace export for the local demo.

One finished execution becomes one immutable Langfuse trace.  The database
transaction only queues it; a separate worker performs network I/O.
"""
import base64
import hashlib
import json
import re
import os
import time
import uuid
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from .db import ROOT, connect, dump

SECRET = re.compile(r'(sk-(?:lf-)?[A-Za-z0-9_-]{12,}|pk-lf-[A-Za-z0-9_-]{12,}|LTAI[A-Za-z0-9]{12,})')


def config():
    values = {k: os.environ.get(k, '').strip() for k in
              ('LANGFUSE_PUBLIC_KEY', 'LANGFUSE_SECRET_KEY', 'LANGFUSE_BASE_URL', 'LANGFUSE_PROJECT_ID')}
    path = ROOT / '.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            if key.strip() in values and not values[key.strip()]:
                values[key.strip()] = value.strip().strip('"\'')
    values['LANGFUSE_BASE_URL'] = values['LANGFUSE_BASE_URL'].rstrip('/') or 'https://cloud.langfuse.com'
    url = urlparse(values['LANGFUSE_BASE_URL'])
    valid_url = (url.scheme == 'https' and bool(url.hostname) or
                 url.scheme == 'http' and url.hostname in ('localhost', '127.0.0.1')) and not url.username and not url.password and not url.query and not url.fragment
    values['configured'] = bool(values['LANGFUSE_PUBLIC_KEY'].startswith('pk-lf-') and
                                values['LANGFUSE_SECRET_KEY'].startswith('sk-lf-') and valid_url)
    return values


def _clean(value, limit=1800):
    if isinstance(value, str):
        return SECRET.sub('[redacted]', value)[:limit]
    raw = SECRET.sub('[redacted]', dump(value))
    if len(raw) > limit:
        raw = dump({'preview': raw[:limit-100], 'truncated': True})
    return raw


def _attributes(values, *, full_io=False):
    out = []
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, bool):
            body = {'boolValue': value}
        elif isinstance(value, int):
            body = {'intValue': str(value)}
        elif isinstance(value, float):
            body = {'doubleValue': value}
        elif isinstance(value, list):
            body = {'arrayValue': {'values': [{'stringValue': _clean(x)} for x in value]}}
        else:
            typ = values.get('langfuse.observation.type')
            limit = 60000 if full_io and key in ('langfuse.observation.input',
                                                 'langfuse.observation.output') else (
                30000 if typ == 'generation' and key in ('langfuse.observation.input',
                                                              'langfuse.observation.output') else (
                7000 if typ in ('tool', 'agent') and key in ('langfuse.observation.input',
                                                           'langfuse.observation.output') else 1800))
            body = {'stringValue': _clean(value, limit=limit)}
        out.append({'key': key, 'value': body})
    return out


def _span_id(trace_id, index):
    return hashlib.sha256(f'{trace_id}:{index}'.encode()).hexdigest()[:16]


def _time_ns(value):
    try:
        return int(datetime.fromisoformat(value).timestamp() * 1_000_000_000)
    except (ValueError, TypeError):
        return time.time_ns()


def _context(kind, scenario, task_id, run_id, session_id):
    return {'langfuse.trace.name': kind, 'langfuse.trace.tags': ['tea-demo', scenario, kind],
            'langfuse.trace.metadata.scenario': scenario,
            'langfuse.trace.metadata.task_id': task_id or '',
            'langfuse.trace.metadata.run_id': run_id or '',
            'langfuse.session.id': session_id or task_id or run_id or '',
            'langfuse.environment': 'local-demo'}


def enqueue(c, event_key, kind, scenario, *, task_id=None, run_id=None,
            session_id=None, started_at=None, input=None, output=None, steps=None):
    """Queue only finished operations. Unique key protects idempotent API retries."""
    if c.execute('SELECT 1 FROM trace_outbox WHERE event_key=?', (event_key,)).fetchone():
        return
    trace_id = uuid.uuid4().hex
    began = _time_ns(started_at)
    ended = max(began + 1_000_000, time.time_ns())
    common = _context(kind, scenario, task_id, run_id, session_id)
    records = []
    containers = {}
    def add(name, typ, source, target, extra=None, parent=None, duration_ms=None, timing_ns=None, group=False):
        index = len(records)
        start = began if not index else min(ended, began + (index * max(1, (ended-began)//max(2, len(steps or [])+2))))
        duration = int(max(1, float(duration_ms or 1)) * 1_000_000)
        finish = ended if not index else min(ended, start + duration)
        if timing_ns:
            start=max(began,min(timing_ns[0],ended-1))
            finish=min(ended,timing_ns[1])
        if group:
            containers[index]=not timing_ns
        attrs = {**common, 'langfuse.observation.type': typ,
                 'langfuse.observation.input': source,
                 'langfuse.observation.output': target, **(extra or {})}
        row = {'traceId': trace_id, 'spanId': _span_id(trace_id, index),
               'name': name, 'kind': 1, 'startTimeUnixNano': str(start),
               'endTimeUnixNano': str(max(start+1, finish)),
               'attributes': _attributes(attrs, full_io=name in ('proactive.scan', 'main_agent.select_and_render')
                                         or name.startswith('workflow.')),
               'status': {'code': 1}}
        if parent is not None:
            row['parentSpanId'] = _span_id(trace_id, parent)
        records.append(row)
    add(kind, 'agent' if kind.startswith(('chat.', 'proactive.')) else 'chain', input or {}, output or {})
    for item in (steps or [])[:180]:
        add(item.get('name', 'step'), item.get('type', 'span'),
            item.get('input', {}), item.get('output', {}), item.get('attributes'),
            item.get('parent', 0), item.get('elapsed_ms'),item.get('timing_ns'),item.get('group',False))
    bounds={}
    indexes={row['spanId']:i for i,row in enumerate(records)}
    for i in range(len(records)-1,0,-1):
        row=records[i]
        left,right=int(row['startTimeUnixNano']),int(row['endTimeUnixNano'])
        if i in bounds:
            child_start,child_end=bounds[i]
            if containers.get(i):
                left,right=child_start,child_end
            else:
                left,right=min(left,child_start),max(right,child_end)
            row.update(startTimeUnixNano=str(left),endTimeUnixNano=str(right))
        parent=indexes[row['parentSpanId']]
        prior=bounds.get(parent,(left,right))
        bounds[parent]=(min(left,prior[0]),max(right,prior[1]))
    body = {'resourceSpans': [{'resource': {'attributes': _attributes({'service.name': 'tea-agent-demo'})},
                               'scopeSpans': [{'scope': {'name': 'tea-agent.observability', 'version': '1'},
                                               'spans': records}]}]}
    c.execute('''INSERT INTO trace_outbox(event_key,trace_id,task_id,run_id,kind,scenario,payload,status,created_at)
                 VALUES(?,?,?,?,?,?,?,?,?)''',
              (event_key, trace_id, task_id, run_id, kind, scenario, dump(body), 'pending',
               datetime.now(timezone.utc).isoformat()))


def _tool_steps(trace):
    spans = []
    for tool in trace or []:
        name = str(tool.get('tool', 'unknown'))
        arguments = tool.get('arguments')
        if name == 'assess_hypothesis_evidence' and isinstance(arguments, dict):
            events = arguments.get('events')
            if isinstance(events, list):
                fields = ('id', 'type', 'status', 'day', 'start_minute', 'end_minute', 'category', 'channel', 'source')
                arguments = {**arguments, 'events': [{k: row[k] for k in fields if k in row}
                                                    for row in events[:8] if isinstance(row, dict)]}
                if len(events) > 8:
                    arguments['omitted_event_count'] = len(events) - 8
        spans.append({'name': 'tool.'+name, 'type': 'tool',
                      'input': {'arguments': arguments, 'bound_context':tool.get('bound_context'),
                                'decision_reason': tool.get('decision_reason')},
                      'output': {'status': tool.get('status'), 'evidence_ref': tool.get('evidence_ref') or tool.get('evidence_id'),
                                 'result': _compact_result(tool.get('result'))},
                      'elapsed_ms': tool.get('elapsed_ms'),
                      'timing_ns':tool.get('timing_ns'),
                      'attributes': {'langfuse.observation.metadata.lane':tool['lane']} if tool.get('lane') else None})
    return spans


def _compact_result(value):
    if not isinstance(value, dict):
        return value
    # Keep short tool responses intact. The prior keys/row_count fallback hid the
    # actual measured values and event text from the trace viewer.
    if len(dump(value)) <= 4500:
        return value
    if isinstance(value.get('topics'),dict):
        topics={}
        for name,topic in value['topics'].items():
            context=topic.get('context',[])
            rows=topic.get('rows',[])
            ranked=sorted(context,key=lambda row:row.get('time_relation')!='overlap')
            topics[name]={'status':topic['status'],'observation_count':len(rows),
                          'context_count':len(context),'source_refs':topic['source_refs'][:6],
                          'observations':[_external_evidence_row(row) for row in rows[:1]],
                          'context':[_external_evidence_row(row) for row in ranked[:2]]}
        return {'status':value.get('status'),'topics':topics}
    keep = ('status', 'quality', 'actual', 'baseline', 'delta', 'pct', 'snapshot_id',
            'expected', 'window', 'history_range', 'sample_days', 'adjustment_pct', 'source_refs',
            'stop_reason', 'eligible', 'reason', 'question', 'linked_orders', 'coverage',
            'formula', 'reconciliation_error', 'metric', 'period', 'source', 'note',
            'orders', 'baseline_orders', 'aov', 'baseline_aov', 'refund', 'baseline_refund',
            'baseline_dates', 'baseline_method', 'decomposition', 'dimension',
            'parent_delta', 'delta_unit', 'current', 'unit', 'limitations')
    if value.get('topic') and 'source_refs' in value:
        return {'topic':value['topic'],'status':value['status'],'source_refs':value['source_refs'],
                'observations':[_external_evidence_row(row) for row in value.get('rows', [])[:4]],
                'context':[_external_evidence_row(row) for row in value.get('context', [])[:4]],
                'omitted_observations':max(0,len(value.get('rows', []))-4),
                'omitted_context':max(0,len(value.get('context', []))-4)}
    if value.get('event_id') and value.get('judgment'):
        return {**{k:value.get(k) for k in ('status','event_id','snapshot_id','judgment','day','baseline_day','target')},
                'windows':{k:{'window':value[k]['window'],'delta_fen':value[k]['delta_fen'],
                             'delta_orders':value[k]['delta_orders']}
                           for k in ('before','active','after') if value.get(k)},
                'controls':[{k:r[k] for k in ('slice','delta_fen','delta_orders')} for r in value.get('controls',[])]}
    if value.get('mode') in ('hybrid','keyword_fallback') and isinstance(value.get('hits'),list):
        fields=('id','article_id','heading','title','source','version','text',
                'keyword_rank','vector_rank','rrf_score')
        return {'status':value.get('status'),'mode':value['mode'],'vector_model':value.get('vector_model'),
                'hits':[{key:hit[key] for key in fields} for hit in value['hits'][:4]],
                'omitted_hits':max(0,len(value['hits'])-4),
                'recall':{lane:[{'id':hit['id'],'rank':hit['rank'],'score':hit['score']}
                                for hit in value.get('recall',{}).get(lane,[])[:4]]
                          for lane in ('keyword','vector')}}
    result = {k: value[k] for k in keep if k in value}
    sales = value.get('sales')
    if isinstance(sales, dict):
        result['sales'] = {k:sales[k] for k in ('metric','quality','actual','baseline','delta',
                            'orders','baseline_orders','aov','baseline_aov','refund',
                            'baseline_refund','decomposition','source') if k in sales}
    dimensions = value.get('dimensions')
    if isinstance(dimensions, dict):
        result['dimensions'] = {
            name:[{k:row[k] for k in ('name','actual','baseline','delta','score') if k in row}
                  for row in rows[:3] if isinstance(row, dict)]
            for name,rows in dimensions.items() if isinstance(rows, list)}
    for key, fields, limit in (
        ('components', ('factor', 'effect'), 4),
        ('candidates', ('skill', 'title', 'status', 'reason', 'evidence_ids', 'event_window_delta_fen'), 5),
        ('rows', ('id','name','type','status','source','aligned','fact','payload',
                  'current','baseline','actual','delta','share','visits','orders'), 5),
    ):
        rows = value.get(key)
        if isinstance(rows, list):
            result[key] = [{k: row[k] for k in fields if k in row}
                           for row in rows[:limit] if isinstance(row, dict)]
    if isinstance(value.get('rows'), list):
        result['row_count'] = len(value['rows'])
        result['omitted_rows'] = max(0,len(value['rows'])-5)
    result['truncated_fields'] = [k for k in value if k not in result]
    return result


def _external_evidence_row(row):
    fields=('id','type','kind','title','fact','day','start_minute','end_minute','status',
            'aligned','time_relation','region_match','coverage','limitations','source','source_url')
    item={key:row[key] for key in fields if row.get(key) is not None}
    if isinstance(row.get('payload'),dict) and row['payload'].get('fact'):
        item['fact']=row['payload']['fact']
    return item


def from_poll(c, result, key, started_at=None):
    main = result.get('main_agent_trace', {})
    steps = _tool_steps(result.get('trace'))
    scan = result.get('scanner', {})
    steps.append({'name': 'proactive.scan', 'type': 'tool',
                  'input': {'snapshot': result.get('snapshot')},
                  'output': {'quality': scan.get('quality'), 'checks': scan.get('checks'),
                             'candidate_events': scan.get('candidates', []),
                             'rejected': scan.get('rejected')}})
    steps.append({'name': 'main_agent.select_and_render', 'type': 'agent',
                  'input': {'selection_policy': main.get('policy'),
                            'candidate_events': main.get('input_events', scan.get('candidates', [])),
                            'recent_deliveries': main.get('recent_deliveries', []),
                            'unchanged_batch': main.get('unchanged_batch'),
                            'memory_recall': main.get('memory_recall'),
                            'model_proposal': (main.get('model') or {}).get('output')},
                  'output': {'selected_event_ids': main.get('selected_event_ids'),
                             'rejected': main.get('rejected'), 'rendered': main.get('rendered'),
                             'delivered': main.get('delivered'), 'selection_source': main.get('selection_source'),
                             'memory_recall': main.get('memory_recall'),
                             'model_status': (main.get('model') or {}).get('status')}})
    model = main.get('model') or {}
    if model:
        steps.append(_model_step('proactive_editor', model))
    enqueue(c, key, 'proactive.poll', result['scenario'], task_id=main.get('task_id'),
            run_id=result['id'], session_id=main.get('task_id') or result['id'],
            started_at=started_at or result.get('created_at'),
            input={'trigger': result.get('trigger'), 'window': 'hour'},
            output={'status': result.get('status'), 'title': result.get('title'),
                    'delivered': main.get('delivered')}, steps=steps)


def _model_step(name, model):
    from .model_gateway import system_prompt
    usage = model.get('usage') or {}
    counts = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens') if k in usage}
    attempted = model.get('status') not in ('not_configured', 'skipped', 'not_needed', 'invalid_endpoint', None)
    messages = model.get('request_messages')
    if not messages and attempted and name in ('intent', 'fact_parser', 'attribution_router', 'attribution_step', 'proactive_editor'):
        messages = [{'role':'system','content':system_prompt(name)}]
    return {'name': 'model.'+name, 'type': 'generation' if attempted else 'span',
            'input': {'slot': name, 'messages': messages,
                      'context_recorded': bool(model.get('request_messages'))},
            'output': {'status': model.get('status'), 'model_response': model.get('output'),
                       'selection_source': model.get('source'), 'validation': model.get('validation'),
                       'fallback_reason': model.get('fallback_reason'),
                       'selection': model.get('selected_event_ids'),
                       'provider_request_id': model.get('provider_request_id')},
            'attributes': {'langfuse.observation.model.name': model.get('model'),
                           'langfuse.observation.usage_details': dump(counts) if counts else None},
            'elapsed_ms': model.get('elapsed_ms'),'timing_ns':model.get('timing_ns')}


def _daily_steps(result):
    steps=[]
    phase_names=('绑定上下文与经营记忆','核对今日交易与贡献','汇集明日计划与外部信息','筛选成稿并保存')
    phases={name:_add_step(steps,{'name':'workflow.phase.'+name,'type':'chain',
                                  'input':{'execution':'按依赖顺序执行'},'output':{'status':'completed'},
                                  'group':True}) for name in phase_names}
    phase_by_node={
        '绑定营业日、观察时点和报告版本':phase_names[0],
        '调取次日经营目标与跟进事项':phase_names[0],
        '获取全店销售额并核对水位':phase_names[1],
        '沿用已固定的今日交易快照':phase_names[1],
        '拆解核心金额贡献':phase_names[1],
        '整合今日经营与店主事实':phase_names[1],
        '获取明日已知计划和履约安排':phase_names[2],
        '读取明日天气、日历和商圈来源快照':phase_names[2],
        '计算同口径基线与回测经验范围':phase_names[2],
        '筛选事实、形成建议并校验模型输出':phase_names[3],
        '保存简报、证据快照和版本':phase_names[3],
    }
    node_ids={}
    for node in result.get('nodes',[]):
        name=node['name']
        output={'status':node.get('status'),'result':node.get('output')}
        if name=='保存简报、证据快照和版本':
            output={'status':node.get('status'),'report_id':result.get('id'),
                    'version':result.get('version'),'evidence_links':result.get('evidence_links')}
        if name=='沿用已固定的今日交易快照':
            output={'status':node.get('status'),'sales':result.get('sales'),
                    'quality':result.get('quality')}
        node_ids[name]=_add_step(steps,{'name':'workflow.'+name,'type':'span',
                'input':{'report_id':result.get('id'),'business_date':result.get('business_date'),
                         'target_date':result.get('target_date')},
                'output':output,'elapsed_ms':node.get('elapsed_ms'),
                'timing_ns':node.get('timing_ns')},phases[phase_by_node[name]])
    tool_nodes={
        'daily_sales':'获取全店销售额并核对水位',
        'daily_contributors':'拆解核心金额贡献',
        'daily_internal':'整合今日经营与店主事实',
        'tomorrow_operations':'获取明日已知计划和履约安排',
        'tomorrow_external':'读取明日天气、日历和商圈来源快照',
        'revenue_forecast':'计算同口径基线与回测经验范围',
    }
    for trace, tool in zip(result.get('trace',[]),_tool_steps(result.get('trace'))):
        _add_step(steps,tool,node_ids[tool_nodes[trace['tool']]])
    memory=result.get('memory_recall') or {}
    if '调取次日经营目标与跟进事项' in node_ids:
        memory_count=sum(len(memory.get(key,[])) for key in ('policies','facts','experiences','followups'))
        _add_step(steps,{'name':'workflow.recall_store_memory','type':'span',
                    'input':{'purpose':'daily','scenario':result.get('scenario'),
                             'target_day':result.get('target_date')},
                    'output':{'matched':memory,'matched_count':memory_count,
                              'reason':'此情境和目标日期没有匹配的经营记忆' if not memory_count else None,
                              'store_profile':(result.get('context') or {}).get('profile')}},
                  node_ids['调取次日经营目标与跟进事项'])
    editor=node_ids.get('筛选事实、形成建议并校验模型输出')
    if editor:
        _add_step(steps,_model_step('daily_editor', result.get('model') or {}),editor)
    return steps


def from_daily(c, result, key, task_id=None, started_at=None):
    enqueue(c, key, 'daily.workflow', result['scenario'], task_id=task_id,
            run_id=result['id'], session_id=task_id or result.get('family_id') or result['id'],
            started_at=started_at or result.get('created_at'),
            input={'period': result.get('period'), 'business_date': result.get('business_date'),
                   'version': result.get('version'), 'parent_report_id': result.get('parent_report_id')},
            output={'status': result.get('status'), 'quality': result.get('quality'),
                    'model_status': (result.get('model') or {}).get('status'),
                    'sales_actual': (result.get('sales') or {}).get('actual'),
                    'sales_delta': (result.get('sales') or {}).get('delta')},
            steps=_daily_steps(result))


def _add_step(steps, item, parent=0):
    steps.append({**item,'parent':parent})
    return len(steps)


def _attribution_steps(steps, detail, task_id):
    investigation=detail.get('investigation') or {}
    timing=detail.get('execution_timing') or {}
    phases=investigation.get('phase_timing_ns') or {}
    if 'memory_recall' in detail:
        _add_step(steps,{'name':'main_agent.recall_store_memory','type':'span',
                         'input':{'task_id':task_id,'purpose':'attribution'},'output':detail['memory_recall'],
                         'timing_ns':timing.get('memory_ns')})
    tool_trace=detail.get('trace') or []
    loaded_skills=[{'name':row.get('arguments',{}).get('name'),'reason':row.get('decision_reason')}
                   for row in tool_trace if row['tool']=='load_skill']
    agent=_add_step(steps,{'name':'main_agent.delegate_attribution','type':'agent','group':True,
                         'timing_ns':timing.get('attribution_ns'),
                         'input':{'task_id':task_id,'question':detail.get('question_original'),
                                  'scope':(detail.get('sales') or {}).get('scope')},
                         'output':{'status':detail.get('status'),'snapshot_id':investigation.get('snapshot_id'),
                                   'assessment':(investigation.get('synthesis') or {}).get('assessment'),
                                   'question':detail.get('question'),'loaded_skills':loaded_skills}})
    stages=investigation.get('lanes') or {}
    outcome=investigation.get('synthesis') or {}
    lane_parents={}
    if stages:
        _add_step(steps,{'name':'attribution.plan','type':'span','input':{'task_id':task_id},
                         'timing_ns':phases.get('plan'),'output':investigation['plan']},agent)
        parallel=_add_step(steps,{'name':'attribution.parallel_collection','type':'chain','group':True,
                                  'input':{'snapshot_id':investigation['snapshot_id']},
                                  'output':{lane:stage.get('status') for lane,stage in stages.items()}},agent)
        for lane in ('internal','external','knowledge'):
            stage=stages[lane]
            lane_parents[lane]=_add_step(steps,{'name':'attribution.collect.'+lane,'type':'chain','group':True,
                                                'output':stage},parallel)

    round_parents={}
    round_actions={}
    probe_refs=set()
    probe_parent=None
    if 'loop_trace' in investigation:
        react=_add_step(steps,{'name':'attribution.react','type':'chain','group':True,
                              'timing_ns':investigation.get('timing_ns'),
                              'input':{'snapshot_id':investigation['snapshot_id'],'round_limit':investigation.get('round_limit')},
                              'output':{'stop_reason':investigation.get('stop_reason'),
                                        'stop_details':investigation.get('stop_details'),
                                        'rounds':len(investigation['loop_trace']),
                                        'model_attempts':investigation.get('model_attempts'),
                                        'selected_branches':[row['id'] for row in investigation.get('selected',[])],
                                        'pending_checks':investigation.get('pending_checks')}},agent)
        probes=investigation.get('branch_probes') or []
        if probes:
            probe_refs={row['evidence_ref'] for row in probes}
            probe_parent=_add_step(steps,{'name':'attribution.probe_candidates','type':'chain','group':True,
                                         'output':{'candidates':probes,'selection':investigation.get('routing')}},react)
        shortlist=investigation.get('routing',{})
        if shortlist.get('model',{}).get('model'):
            model=shortlist['model']
            _add_step(steps,{**_model_step('attribution_router',model),'timing_ns':shortlist.get('timing_ns'),
                             'output':{'status':shortlist['status'],'branch_ids':shortlist['selected_branch_ids'],
                                       'selected_by':shortlist['selected_by'],
                                       'provider_request_id':model.get('provider_request_id')}},react)
        for turn in investigation['loop_trace']:
            parent=react
            if turn['kind']=='open' or turn['decision'].get('model'):
                parent=_add_step(steps,{'name':'attribution.react.round.'+str(turn['round']),'type':'span','group':True,
                                    'timing_ns':turn.get('timing_ns'),
                                    'input':{'allowed_action_ids':turn.get('allowed_action_ids')},
                                    'output':{'action_id':turn['action_id'],'decision':turn['decision'],
                                              'evidence_ref':turn.get('evidence_ref'),
                                              'observation':_compact_result(turn.get('observation'))}},react)
            if turn['decision'].get('model'):
                _add_step(steps,_model_step('attribution_step',turn['decision']),parent)
            refs=turn.get('tool_refs') or [turn.get('evidence_ref')]
            round_parents.update({ref:parent for ref in refs if ref})
            round_actions.update({ref:turn['action_id'] for ref in refs if ref})
    verification=agent
    if outcome:
        verification=_add_step(steps,{'name':'attribution.cross_validation','type':'chain','group':True,
                                       'timing_ns':phases.get('synthesis'),
                                       'input':{'snapshot_id':investigation['snapshot_id'],
                                                'checks':[row['evidence_ref'] for row in outcome['checks']]},
                                       'output':{k:outcome[k] for k in ('assessment','supported_refs','contradiction_refs',
                                                                        'causal_amount_identified')}},agent)
    for tool in tool_trace:
        if tool['tool'] in ('save_analysis_step','load_skill'):
            continue
        ref=tool.get('evidence_ref')
        parent=probe_parent if ref in probe_refs else round_parents.get(ref) or lane_parents.get(tool.get('lane'))
        if parent is None:
            wrap_up=tool['tool']=='request_owner_clarification' or tool.get('arguments',{}).get('name') in (
                'clarification-planning','action-verification')
            parent=verification if wrap_up else agent
        item=_tool_steps([tool])[0]
        action_id=round_actions.get(tool.get('evidence_ref'))
        if action_id:
            item['attributes']={**(item['attributes'] or {}),'langfuse.observation.metadata.action_id':action_id}
        _add_step(steps,item,parent)
    if detail.get('brief_answer'):
        _add_step(steps,{'name':'attribution.store_owner_brief','type':'span',
                         'timing_ns':phases.get('brief'),
                         'input':{'assessment':outcome.get('assessment'),'evidence_refs':outcome.get('supported_refs')},
                         'output':detail['brief_answer']},agent)


def from_chat(c, thread, key, scenario, started_at):
    messages = thread.get('messages') or []
    last = next((m for m in reversed(messages) if m.get('role') == 'assistant' and m.get('kind') != 'welcome'), None)
    if not last:
        return
    user = next((m for m in reversed(messages) if m.get('role') == 'user'), None)
    p = last.get('payload') or {}
    task_id = p.get('task_id') or (thread.get('active_task') or {}).get('id')
    detail = last.get('result') or p.get('result') or {}
    routing = p.get('routing') or (user or {}).get('payload', {}).get('routing') or {}
    kind = 'chat.'+last['kind']
    steps = []
    if routing:
        route=_add_step(steps,{'name': 'main_agent.route', 'type': 'span','group':True,
                      'timing_ns':routing.get('timing_ns'),
                      'input': {'question': (user or {}).get('text'),
                                'active_task_before': routing.get('active_task_before'),
                                'requested_period': routing.get('requested_period'),
                                'requested_filters': routing.get('requested_filters')},
                      'output': {k: routing.get(k) for k in ('route','same_task','task_id','decision_source',
                                                            'period','filters','route_checks')}})
        if routing.get('model'):
            _add_step(steps,_model_step('intent', routing['model']),route)
    if last['kind'] == 'fact_query':
        decision=detail.get('decision') or {}
        steps.append({'name': 'fact_query.plan', 'type': 'span',
                      'input': {'question': (user or {}).get('text'),
                                'context': (user or {}).get('payload', {}).get('context'),
                                'rule_spec': decision.get('rule_spec')},
                      'output': {'query_spec': detail.get('query_spec'),
                                 'model_proposal': decision.get('output'),
                                 'selection_source': decision.get('source'),
                                 'validation': decision.get('validation'),
                                 'fallback_reason': decision.get('fallback_reason')}})
        if decision.get('model'):
            steps.append(_model_step('fact_parser', decision))
    if last['kind'] == 'daily':
        steps += _daily_steps(detail)
    elif last['kind']=='diagnosis':
        if p.get('dispatch_command')=='open_case':
            _add_step(steps,{'name':'main_agent.read_saved_diagnosis','type':'span',
                             'output':{'case_id':p.get('case_id'),'version':p.get('version')}})
        else:
            _attribution_steps(steps,detail,task_id)
        reply_start=p.get('reply_started_ns')
        _add_step(steps,{'name':'main_agent.reply','type':'span',
                         'timing_ns':[reply_start,time.time_ns()] if reply_start else None,
                         'output':{'status':detail.get('status'),'answer':last.get('text')}})
    else:
        steps += _tool_steps(detail.get('trace'))
    investigation = detail.get('investigation') or {}
    enqueue(c, key, kind, scenario, task_id=task_id,
            run_id=p.get('run_id') or p.get('case_id'),
            session_id=task_id or thread.get('thread', {}).get('id'), started_at=started_at,
            input={'question': (user or {}).get('text'), 'command': last['kind'],
                   'context': (user or {}).get('payload', {}).get('context')},
            output={'answer': last.get('text'), 'status': detail.get('status'),
                    'query_spec': detail.get('query_spec'),
                    'source_refs': detail.get('source_refs'),
                    'case_id': p.get('case_id'), 'version': p.get('version'),
                    'snapshot_id': investigation.get('snapshot_id')}, steps=steps)


def _auth(cfg):
    return 'Basic '+base64.b64encode((cfg['LANGFUSE_PUBLIC_KEY']+':'+cfg['LANGFUSE_SECRET_KEY']).encode()).decode()


def _request(cfg, path, body=None):
    headers = {'Authorization': _auth(cfg), 'x-langfuse-ingestion-version': '4'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    request = Request(cfg['LANGFUSE_BASE_URL']+path,
                      data=body.encode() if body is not None else None,
                      headers=headers, method='POST' if body is not None else 'GET')
    with urlopen(request, timeout=8) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def deliver_one():
    cfg = config()
    if not cfg['configured']:
        return False
    with connect() as c:
        row = c.execute("""SELECT * FROM trace_outbox WHERE status='pending' AND next_attempt_at<=?
                           ORDER BY created_at LIMIT 1""", (int(time.time()),)).fetchone()
    if not row:
        return False
    try:
        project_id = cfg['LANGFUSE_PROJECT_ID']
        if not project_id:
            data = _request(cfg, '/api/public/projects')
            project_id = data['data'][0]['id']
        if not re.fullmatch(r'[A-Za-z0-9_-]{5,100}', project_id):
            raise ValueError('invalid_project_id')
        _request(cfg, '/api/public/otel/v1/traces', row['payload'])
        with connect() as c:
            c.execute("UPDATE trace_outbox SET status='delivered',attempts=attempts+1,last_error=NULL,delivered_at=? WHERE event_key=?",
                      (datetime.now(timezone.utc).isoformat(), row['event_key']))
            c.execute("INSERT INTO settings(key,value) VALUES('langfuse_project_id',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (project_id,))
        return True
    except HTTPError as error:
        failure = 'HTTP '+str(error.code)
    except (URLError, OSError, ValueError, KeyError, IndexError, TypeError):
        failure = 'network_or_configuration_error'
    with connect() as c:
        attempts = row['attempts']+1
        c.execute('UPDATE trace_outbox SET attempts=?,last_error=?,next_attempt_at=? WHERE event_key=?',
                  (attempts, failure, int(time.time())+min(300, 5*2**min(attempts, 6)), row['event_key']))
    return False


def worker(stop):
    while not stop.wait(3):
        try:
            for _ in range(8):
                if not deliver_one():
                    break
        except Exception:
            # Export failure must never take down the shop assistant.
            pass


def status(c):
    cfg = config()
    counts = {r['status']: r['n'] for r in c.execute('SELECT status,count(*) AS n FROM trace_outbox GROUP BY status')}
    latest = c.execute("SELECT last_error FROM trace_outbox WHERE last_error IS NOT NULL ORDER BY created_at DESC LIMIT 1").fetchone()
    return {'configured': cfg['configured'], 'base_url': cfg['LANGFUSE_BASE_URL'],
            'pending': counts.get('pending', 0), 'delivered': counts.get('delivered', 0),
            'last_error': latest[0] if latest else None}


def traces(c, *, task_id=None, run_id=None):
    cfg = config()
    project = cfg['LANGFUSE_PROJECT_ID'] or (c.execute("SELECT value FROM settings WHERE key='langfuse_project_id'").fetchone() or [None])[0]
    if task_id:
        rows = c.execute('SELECT * FROM trace_outbox WHERE task_id=? ORDER BY created_at DESC LIMIT 50', (task_id,))
    elif run_id:
        rows = c.execute('SELECT * FROM trace_outbox WHERE run_id=? ORDER BY created_at DESC LIMIT 50', (run_id,))
    else:
        rows = c.execute('SELECT * FROM trace_outbox ORDER BY created_at DESC LIMIT 50')
    return [{'trace_id': r['trace_id'], 'kind': r['kind'], 'task_id': r['task_id'],
             'run_id': r['run_id'], 'status': r['status'], 'attempts': r['attempts'],
             'last_error': r['last_error'], 'created_at': r['created_at'],
             'url': cfg['LANGFUSE_BASE_URL']+'/project/'+project+'/traces/'+r['trace_id']
             if project and r['status']=='delivered' else None} for r in rows]
