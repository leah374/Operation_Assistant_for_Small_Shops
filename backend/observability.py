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


def _attributes(values):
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
            body = {'stringValue': _clean(value)}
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
    def add(name, typ, source, target, extra=None, parent=None, duration_ms=None):
        index = len(records)
        start = began if not index else min(ended, began + (index * max(1, (ended-began)//max(2, len(steps or [])+2))))
        duration = int(max(1, float(duration_ms or 1)) * 1_000_000)
        finish = ended if not index else min(ended, start + duration)
        attrs = {**common, 'langfuse.observation.type': typ,
                 'langfuse.observation.input': _clean(source),
                 'langfuse.observation.output': _clean(target), **(extra or {})}
        row = {'traceId': trace_id, 'spanId': _span_id(trace_id, index),
               'name': name, 'kind': 1, 'startTimeUnixNano': str(start),
               'endTimeUnixNano': str(max(start+1, finish)), 'attributes': _attributes(attrs),
               'status': {'code': 1}}
        if parent is not None:
            row['parentSpanId'] = _span_id(trace_id, parent)
        records.append(row)
    add(kind, 'agent' if kind.startswith(('chat.', 'proactive.')) else 'chain', input or {}, output or {})
    for item in (steps or [])[:90]:
        add(item.get('name', 'step'), item.get('type', 'span'),
            item.get('input', {}), item.get('output', {}), item.get('attributes'),
            item.get('parent', 0), item.get('elapsed_ms'))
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
                      'input': {'arguments': arguments, 'decision_reason': tool.get('decision_reason')},
                      'output': {'status': tool.get('status'), 'evidence_ref': tool.get('evidence_ref') or tool.get('evidence_id'),
                                 'result': _compact_result(tool.get('result'))},
                      'elapsed_ms': tool.get('elapsed_ms'),
                      'attributes': {'langfuse.observation.metadata.lane':tool['lane']} if tool.get('lane') else None})
    return spans


def _compact_result(value):
    if not isinstance(value, dict):
        return value
    keep = ('status', 'quality', 'actual', 'baseline', 'delta', 'pct', 'snapshot_id',
            'expected', 'window', 'history_range', 'sample_days', 'adjustment_pct', 'source_refs',
            'stop_reason', 'eligible', 'reason', 'question', 'linked_orders', 'coverage',
            'formula', 'reconciliation_error')
    if value.get('topic') and 'source_refs' in value:
        return {'topic':value['topic'],'status':value['status'],'source_refs':value['source_refs'],
                'observations':[{k:r.get(k) for k in ('id','type','status','aligned','region_match')}
                                for r in value['rows'][:4]],
                'context':[{k:r.get(k) for k in ('id','time_relation','region_match','status','source')}
                           for r in value['context'][:4]]}
    if value.get('event_id') and value.get('judgment'):
        return {**{k:value.get(k) for k in ('status','event_id','snapshot_id','judgment','day','baseline_day','target')},
                'windows':{k:{'window':value[k]['window'],'delta_fen':value[k]['delta_fen'],
                             'delta_orders':value[k]['delta_orders']}
                           for k in ('before','active','after') if value.get(k)},
                'controls':[{k:r[k] for k in ('slice','delta_fen','delta_orders')} for r in value.get('controls',[])]}
    if value.get('mode') in ('hybrid','keyword_fallback') and isinstance(value.get('hits'),list):
        fields=('id','article_id','heading','version','keyword_rank','vector_rank','rrf_score')
        return {'status':value.get('status'),'mode':value['mode'],'vector_model':value.get('vector_model'),
                'hits':[{key:hit[key] for key in fields} for hit in value['hits'][:4]],
                'recall':{lane:[{'id':hit['id'],'rank':hit['rank'],'score':hit['score']}
                                for hit in value.get('recall',{}).get(lane,[])[:4]]
                          for lane in ('keyword','vector')}}
    result = {k: value[k] for k in keep if k in value}
    for key, fields, limit in (
        ('components', ('factor', 'effect'), 4),
        ('candidates', ('skill', 'title', 'status', 'reason', 'evidence_ids', 'event_window_delta_fen'), 5),
    ):
        rows = value.get(key)
        if isinstance(rows, list):
            result[key] = [{k: row[k] for k in fields if k in row}
                           for row in rows[:limit] if isinstance(row, dict)]
    result['keys'] = list(value)[:20]
    result['row_count'] = len(value['rows']) if isinstance(value.get('rows'), list) else None
    return result


def from_poll(c, result, key, started_at=None):
    main = result.get('main_agent_trace', {})
    steps = _tool_steps(result.get('trace'))
    scan = result.get('scanner', {})
    steps.append({'name': 'proactive.scan', 'type': 'tool',
                  'input': {'snapshot': result.get('snapshot')},
                  'output': {'quality': scan.get('quality'), 'checks': scan.get('checks'),
                             'candidate_ids': [x.get('id') for x in scan.get('candidates', [])],
                             'rejected': scan.get('rejected')}})
    steps.append({'name': 'main_agent.select_and_render', 'type': 'agent',
                  'input': {'candidate_ids': main.get('input_event_ids')},
                  'output': {'selected_event_ids': main.get('selected_event_ids'),
                             'rejected': main.get('rejected'), 'rendered': main.get('rendered'),
                             'delivered': main.get('delivered'), 'selection_source': main.get('selection_source'),
                             'memory_recall': main.get('memory_recall')}})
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
    usage = model.get('usage') or {}
    counts = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens') if k in usage}
    attempted = model.get('status') not in ('not_configured', 'skipped', 'not_needed', 'invalid_endpoint', None)
    return {'name': 'model.'+name, 'type': 'generation' if attempted else 'span',
            'input': {'slot': name},
            'output': {'status': model.get('status'), 'selection': model.get('selected_event_ids'),
                       'provider_request_id': model.get('provider_request_id')},
            'attributes': {'langfuse.observation.model.name': model.get('model'),
                           'langfuse.observation.usage_details': dump(counts) if counts else None},
            'elapsed_ms': model.get('elapsed_ms')}


def _daily_steps(result):
    steps = [{'name': 'workflow.'+x.get('name', 'node'), 'type': 'span',
              'input': {}, 'output': {'status': x.get('status')}, 'elapsed_ms': x.get('elapsed_ms')}
             for x in result.get('nodes', [])]
    steps += _tool_steps(result.get('trace'))
    if result.get('memory_recall'):
        steps.append({'name':'workflow.recall_store_memory','type':'span',
                      'input':{'purpose':'daily','target_day':result.get('target_date')},
                      'output':result['memory_recall']})
    steps.append(_model_step('daily_editor', result.get('model') or {}))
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
        steps.append({'name': 'main_agent.route', 'type': 'agent',
                      'input': {'question': (user or {}).get('text'), 'active_task': task_id},
                      'output': {k: routing.get(k) for k in ('route','same_task','task_id','decision_source','period','filters')}})
        if routing.get('model'):
            steps.append(_model_step('intent', routing['model']))
    if last['kind'] == 'fact_query':
        steps.append({'name': 'fact_query.plan', 'type': 'span',
                      'input': {'question': (user or {}).get('text')},
                      'output': {'query_spec': detail.get('query_spec'), 'decision': detail.get('decision')}})
        if (detail.get('decision') or {}).get('model'):
            steps.append(_model_step('fact_parser', detail['decision']))
    if last['kind'] == 'daily':
        steps += _daily_steps(detail)
    else:
        steps += _tool_steps(detail.get('trace'))
    if 'memory_recall' in detail:
        steps.insert(0,{'name':'main_agent.recall_store_memory','type':'span',
                        'input':{'task_id':task_id,'purpose':'attribution'},
                        'output':detail['memory_recall']})
    investigation = detail.get('investigation') or {}
    if investigation.get('lanes'):
        stages=investigation['lanes']
        outcome=investigation['synthesis']
        pipeline=[
            {'name':'attribution.plan','type':'span','input':{'task_id':task_id},'output':investigation['plan']},
            {'name':'attribution.parallel_collection','type':'chain',
             'input':{'snapshot_id':investigation['snapshot_id']},
             'output':{'internal':stages['internal'],'knowledge':stages['knowledge'],
                       'external':{name:{k:topic[k] for k in ('status','evidence_ref','observations')}
                                   for name,topic in stages['external']['topics'].items()}}},
            {'name':'attribution.cross_validation','type':'span',
             'input':{'snapshot_id':investigation['snapshot_id'],'checks':[row['evidence_ref'] for row in outcome['checks']]},
             'output':{k:outcome[k] for k in ('assessment','supported_refs','contradiction_refs','causal_amount_identified')}},
        ]
        route_index=next((i for i,step in enumerate(steps) if step['name'].startswith('tool.')),len(steps))
        steps[route_index:route_index]=pipeline[:2]
    for turn in investigation.get('loop_trace', []):
        steps.append({'name': 'attribution.react.round.'+str(turn.get('round')), 'type': 'agent',
                      'input': {'allowed_action_ids': turn.get('allowed_action_ids')},
                      'output': {'action_id': turn.get('action_id'), 'decision': turn.get('decision'),
                                 'evidence_ref': turn.get('evidence_ref'),
                                 'observation': _compact_result(turn.get('observation'))}})
        if (turn.get('decision') or {}).get('model'):
            steps.append(_model_step('attribution_step', turn['decision']))
    if investigation.get('lanes'):
        steps.append(pipeline[2])
    if detail.get('brief_answer'):
        steps.append({'name':'attribution.store_owner_brief','type':'span',
                      'input':{'assessment':investigation.get('synthesis',{}).get('assessment'),
                               'evidence_refs':investigation.get('synthesis',{}).get('supported_refs')},
                      'output':detail['brief_answer']})
    enqueue(c, key, kind, scenario, task_id=task_id,
            run_id=p.get('run_id') or p.get('case_id'),
            session_id=task_id or thread.get('thread', {}).get('id'), started_at=started_at,
            input={'question': (user or {}).get('text'), 'command': last['kind'],
                   'context': (user or {}).get('payload', {}).get('context')},
            output={'answer': last.get('text'), 'status': detail.get('status'),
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
