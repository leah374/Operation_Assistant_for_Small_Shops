"""Intake, concurrent collection and evidence synthesis for the attribution subagent."""
from concurrent.futures import ThreadPoolExecutor
from sqlite3 import Error as SQLiteError

from . import db
from .attribution_sources import TOPICS
from .tools import ToolRunner


DETAIL_TOPICS = {
    'weather-calendar': ('weather','calendar'),
    'district-competition': ('neighborhood','events','competition','local_market'),
    'external-factors': ('neighborhood','events','competition','local_market','online','weather','calendar'),
}


def _external_read(case, detail_topics):
    worker=ToolRunner(None,case['scenario'],case['as_of'])
    try:
        with db.connect() as connection:
            connection.execute('PRAGMA query_only=ON')
            connection.execute('BEGIN')
            worker.c=connection
            result=worker.call('scan_external_signals',period=case['period'],detail_topics=detail_topics)
    except SQLiteError:
        result={'error':'source_unavailable'}
    return result.get('topics',{}),worker.trace


def _knowledge_read(case, question, last_day):
    worker=ToolRunner(None,case['scenario'],case['as_of'])
    result=worker.call('search_business_knowledge',question=question[:1800],as_of=last_day,limit=3)
    return result,worker.trace


def _join_trace(runner, trace, lane):
    references={}
    for step in trace:
        ref=f'tool:{len(runner.trace)+1}'
        runner.trace.append({**step,'evidence_ref':ref,'lane':lane})
        references[step['tool']]=ref
    return references


def collect(investigation, plan):
    """External SQLite reads and RAG run beside the internal lane on independent workers.

    The internal lane stays on the case transaction so it can see a clarification
    written immediately before this revision, as well as the frozen ledger.
    """
    inv=investigation
    runner=inv.runner
    detail_topics=sorted({topic for skill in plan['focus_skills'] for topic in DETAIL_TOPICS.get(skill,())})
    inv.load('external-factors','核对外部来源的覆盖、可用时点、地域与证据等级')
    with ThreadPoolExecutor(max_workers=2,thread_name_prefix='attribution') as pool:
        external_job=pool.submit(_external_read,inv.case,detail_topics)
        knowledge_job=pool.submit(_knowledge_read,inv.case,plan['question'],plan['dates'][-1])
        begin=len(runner.trace)
        triage=runner.call('get_triage_summary')
        inside=runner.call('get_store_events',period=plan['period'],node={})
        for step in runner.trace[begin:]:
            step['lane']='internal'
        internal_refs={step['tool']:step.get('evidence_ref') for step in runner.trace[begin:]}
        external,trace=external_job.result()
        external_refs=_join_trace(runner,trace,'external')
        knowledge,trace=knowledge_job.result()
        knowledge_refs=_join_trace(runner,trace,'knowledge')
    topics={}
    for key,label,_ in TOPICS.values():
        source=external.get(key,{})
        topics[key]={'label':label,'status':source.get('status','unavailable'),
                     'evidence_ref':external_refs.get('scan_external_signals'),'source_refs':source.get('source_refs',[]),
                     'observations':len(source.get('rows',[])),'context':source.get('context',[])}
    lanes={'internal':{'status':'unavailable' if (triage.get('error') or inside.get('error')) else 'ready',
                       'tool_refs':internal_refs,'observations':len(inside.get('rows',[]))},
           'external':{'status':'ready' if all(v['status']!='unavailable' for v in topics.values()) else
                       'partial' if any(v['status']!='unavailable' for v in topics.values()) else 'unavailable',
                       'topics':topics},
           'knowledge':{'status':knowledge.get('mode','unavailable'),'tool_refs':knowledge_refs}}
    external_events=[event for topic in external.values() for event in topic.get('rows',[])]
    return triage,inside.get('rows',[])+external_events,knowledge,lanes


def synthesis(candidates, checks, local_reviews):
    """Resolve from same-scope checks while retaining narrower disagreements."""
    findings=[]
    for original in candidates:
        item={**original}
        ref=item['evidence_ids'][0]
        cross=next((checks[key] for key in item['evidence_ids'] if key in checks),None)
        verdict=(cross or {}).get('result',{})
        if cross and cross.get('evidence_ref'):
            item['verification_ref']=cross['evidence_ref']
        if verdict.get('judgment')=='conflicting' and item['status']=='supported':
            item['status']='hypothesis'
            item['reason']='与事件时间对齐的交易对照未出现预期方向，当前证据不足以确认该解释。'
        item['local_checks']=[
            {'scope':review['scope'],'status':candidate['status'],'evidence_ref':review['evidence_ref']}
            for review in local_reviews for candidate in review['candidates']
            if ref==candidate['evidence_ids'][0]
        ]
        item['lane']='external' if item['skill']=='external-demand' else 'internal'
        findings.append(item)
    priority={'supported':0,'hypothesis':1,'refuted':2}
    findings.sort(key=lambda row:(priority[row['status']],not bool(row.get('verification_ref')),
                                 -abs(row.get('event_window_delta_fen',row['affected_delta']))))
    mechanisms={row['lane'] for row in findings if row['status']=='supported'}
    pending=[{'event_id':row['evidence_ids'][0],'lane':row['lane'],'title':row['title']}
             for row in findings if row['status']!='refuted' and not row.get('verification_ref')]
    return findings,{
        'assessment':'multiple_supported' if len(mechanisms)>1 else 'supported' if mechanisms else 'unresolved',
        'supported_refs':[row['evidence_ids'][0] for row in findings if row['status']=='supported'],
        'contradiction_refs':[row['evidence_ids'][0] for row in findings if row['status']=='refuted' or
                              checks.get(row['evidence_ids'][0],{}).get('result',{}).get('judgment')=='conflicting'],
        'pending':pending,
        'checks':[{k:value[k] for k in ('event_id','lane','evidence_ref','result')} for value in checks.values()],
        'causal_amount_identified':False,
    }
