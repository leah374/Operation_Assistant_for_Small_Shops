"""One business investigation may span many messages, revisions and source pushes."""
import json
from time import time_ns

from .db import dump
from .model_gateway import invoke
from .tools import PERIODS

CAUSE_WORDS = ('为什么', '原因', '归因', '导致', '影响销售', '如何改善', '怎么改善',
               '怎么办', '问题在哪', '哪里出了问题', '解释', '分析', '排查', '怎么回事')
FACT_WORDS = ('多少', '几单', '几杯', '排名', '排行', 'top', 'TOP', '列出', '哪个', '哪些',
              '分别', '目前', '当前', '查询', '查一下', '看一下', '是什么','贡献')
FOLLOW_WORDS = ('这个', '这次', '刚才', '继续', '再查', '进一步', '那', '它', '同一',
                '上面', '再看看', '具体')
PERIOD_ANSWERS = {'今天':'today','今日':'today','昨天':'yesterday','昨日':'yesterday',
                  '近一小时':'hour','过去一小时':'hour','这一小时':'hour','近1小时':'hour',
                  '近7天':'week','本周':'week','近28天':'month','本月':'month'}


def event(c, task_id, kind, payload):
    from .agent import now
    c.execute('INSERT INTO task_events(task_id,created_at,kind,payload) VALUES(?,?,?,?)',
              (task_id, now(), kind, dump(payload)))


def link_message(c, message_id, task_id):
    row=c.execute('SELECT payload FROM messages WHERE id=?',(message_id,)).fetchone()
    if not row:return
    payload=json.loads(row[0]);payload['task_id']=task_id
    c.execute('UPDATE messages SET payload=? WHERE id=?',(dump(payload),message_id))


def create(c, thread, scenario, kind, subject, period=None, filters=None, *,
           case_id=None, source_id=None, activate=True):
    from .agent import now, uid
    task_id = uid('task'); stamp = now()
    c.execute('''INSERT INTO tasks(id,conversation_id,scenario,kind,status,subject,period,filters,
                 case_id,source_id,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
              (task_id,thread,scenario,kind,'active',subject[:300],period,dump(filters or {}),
               case_id,source_id,stamp,stamp))
    if activate:
        c.execute('UPDATE conversations SET active_task=? WHERE id=?',(task_id,thread))
    event(c,task_id,'created',{'kind':kind,'period':period,'filters':filters or {},'source_id':source_id})
    return task_id


def update(c, task_id, *, status=None, case_id=None, period=None, filters=None):
    from .agent import now
    row = c.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
    if not row:raise ValueError('任务不存在')
    c.execute('UPDATE tasks SET status=?,case_id=?,filters=?,period=?,updated_at=? WHERE id=?',
              (status or row['status'],case_id if case_id is not None else row['case_id'],
               dump(filters) if filters is not None else row['filters'],
               period if period is not None else row['period'],now(),task_id))
    event(c,task_id,'updated',{'status':status or row['status'],'case_id':case_id,'period':period})


def active(c, thread):
    row=c.execute('''SELECT t.* FROM tasks t JOIN conversations x ON x.active_task=t.id
                     WHERE x.id=? AND t.conversation_id=?''',(thread,thread)).fetchone()
    return dict(row) if row else None


def _rules(text):
    if any(w in text for w in CAUSE_WORDS):
        return 'attribution'
    if any(w in text for w in FACT_WORDS):
        return 'fact_query'
    return 'attribution'


def route(c, text, thread, context, period):
    """Model proposal is checked against the deterministic scope and causal guard."""
    current=active(c,thread)
    proposed = _rules(text)
    requested_filters=context.get('filters') or {}
    current_filters=json.loads(current['filters']) if current else {}
    if (current and current['kind']=='fact_query' and current['status']=='awaiting_input'
            and PERIOD_ANSWERS.get(text.rstrip('。！!?？'))==period and period is not None):
        return {'route':'fact_query','same_task':True,'task_id':current['id'],'period':period,
                'filters':current_filters,'decision_source':'scope_reply','model':{'status':'not_needed'},
                'active_task_before':{k:current[k] for k in ('id','kind','status','subject','period')},
                'requested_period':period,'requested_filters':requested_filters}
    model_started=time_ns()
    model = invoke('intent', {'question':text,
                              'active_task':{k:current[k] for k in ('id','kind','status','subject','period','filters') if k in current} if current else None,
                              'context':context,'period':period,'allowed_routes':['fact_query','attribution']})
    model_finished=time_ns()
    out=model.get('output') or {}
    valid=model.get('status')=='ok' and out.get('route') in ('fact_query','attribution') and type(out.get('same_task')) is bool
    route_name=out['route'] if valid else proposed
    # “广告归因售券额” is a metric name, not a request for causal diagnosis.
    explicit_cause=any(w in text for w in CAUSE_WORDS if w!='归因') or (
        '归因' in text and not any(w in text for w in ('广告归因售券额','平台归因售券额')))
    if explicit_cause:
        route_name='attribution'
    filling_scope=bool(current and current['kind']=='attribution' and
                       current['status']=='awaiting_input' and current['period'] is None and
                       period in PERIODS and not explicit_cause and
                       not any(w in text for w in FACT_WORDS))
    scope_changed=bool(current and (period in PERIODS and current['period'] and period!=current['period']
                       or requested_filters and requested_filters!=current_filters or context.get('as_of') is not None))
    compatible=bool(current and current['status'] in ('active','awaiting_input','completed') and
                    (not scope_changed or filling_scope))
    followup=any(text.startswith(w) for w in FOLLOW_WORDS)
    suggested_same=True if filling_scope else (out['same_task'] if valid else followup)
    if filling_scope:
        route_name='attribution'
    if route_name=='fact_query' and current and current['kind']=='attribution':
        suggested_same=followup
    same=bool(compatible and suggested_same and
              (current['kind']=='attribution' or current['kind']==route_name))
    return {'route':route_name,'same_task':bool(same),'task_id':current['id'] if same else None,
            'period':period or (current['period'] if same else None),
            'filters':requested_filters or (current_filters if same else {}),
            'active_task_before':{k:current[k] for k in ('id','kind','status','subject','period') } if current else None,
            'requested_period':period,'requested_filters':requested_filters,
            'decision_source':'scope_completion' if filling_scope else (
                'validated_model' if valid and (not explicit_cause or route_name==out['route']) else 'rules'),
            'route_checks':{'model_schema_valid':valid,'explicit_cause':explicit_cause,
                            'scope_changed':scope_changed,'scope_completion':filling_scope,
                            'current_task_compatible':compatible,
                            'model_proposed_route':out.get('route'),'model_proposed_same_task':out.get('same_task')},
            'model':{**model,'timing_ns':[model_started,model_finished]}}
