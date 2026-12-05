"""Store-scoped memory, with evidence references and a version history."""
import json
import re
from datetime import date, timedelta
from uuid import uuid4

from .db import SCENARIOS, TODAY, dump

STORE_ID = 'tea_001'
STORE_SCOPE = 'store'
OWNER_KINDS = {'goal', 'preference', 'followup'}
SCOPE_KEYS = ('category1', 'category2', 'product', 'channel')
OPEN_ENDED = '9999-12-31'
DISPLAY_KINDS = ('daily', 'diagnosis', 'goal', 'preference', 'followup')
ACTIVE_STATES = ('active', 'verified', 'tentative')


def migrate(c):
    columns = {row['name'] for row in c.execute('PRAGMA table_info(memories)')}
    if 'store_id' not in columns:
        c.execute("ALTER TABLE memories ADD COLUMN store_id TEXT NOT NULL DEFAULT 'tea_001'")
    if 'updated_at' not in columns:
        c.execute("ALTER TABLE memories ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")
    c.execute('''CREATE INDEX IF NOT EXISTS ix_memories_recall
                 ON memories(store_id,scenario,kind,status,valid_until,valid_from)''')


def _stamp():
    from .agent import now
    return now()


def _remember(c, row, *, old=None):
    stamp = _stamp()
    if old:
        c.execute('INSERT OR IGNORE INTO memory_versions VALUES(?,?,?)',
                  (old['id'],old['version'],dump(dict(old))))
    names = ('id','kind','title','scenario','category','symptom','content',
             'source_id','status','valid_from','valid_until','version','store_id','updated_at')
    item = {**row, 'content':dump(row['content']), 'store_id':STORE_ID, 'updated_at':stamp,
            'version':old['version']+1 if old else 1}
    if old:
        c.execute('''UPDATE memories SET title=?,category=?,symptom=?,content=?,status=?,
                     valid_from=?,valid_until=?,version=?,updated_at=? WHERE id=?''',
                  tuple(item[key] for key in ('title','category','symptom','content','status','valid_from',
                                               'valid_until','version','updated_at','id')))
    else:
        c.execute('INSERT INTO memories('+','.join(names)+') VALUES('+','.join('?' for _ in names)+')',
                  tuple(item[key] for key in names))
    return item


def _content(row):
    return json.loads(row['content'])


def record_fact(c, fact, *, scenario):
    memory_id = 'mem:'+fact['id']
    scope = {'category1':fact['category'], 'channel':fact['channel']}
    content = {'fact':fact['note'], 'type':fact['type'], 'scope':scope, 'day':fact['day'],
               'start':fact['start_minute'], 'end':fact['end_minute'],
               'known_minute':fact['available_minute'],'source':'店主确认',
               'evidence_refs':[fact['id']], 'verification':'现场事实'}
    return _remember(c,{'id':memory_id,'kind':'daily','title':'经营事实 · '+fact['note'][:25],
                       'scenario':scenario, 'category':fact['category'], 'symptom':'any',
                       'content':content,'source_id':fact['id'],'status':'active',
                       'valid_from':fact['day'],'valid_until':fact['day']})


def update_fact_record(c, fact_id, *, retracted=False, end=None):
    old=c.execute("SELECT * FROM memories WHERE id=? AND kind='daily'",('mem:'+fact_id,)).fetchone()
    if not old:
        return
    content=_content(old)
    if end is not None:
        content.update(end=end,resolution='已恢复，保留历史记录')
    _remember(c,{**dict(old),'content':content,'status':'retracted' if retracted else old['status']},old=old)


def record_diagnosis(c, case, result):
    key='mem:'+case['id']
    old=c.execute('SELECT * FROM memories WHERE id=?',(key,)).fetchone()
    if old and old['status'] in ('archived','retracted'):
        return
    filters=json.loads(case['filters'])
    candidates=result.get('candidates',[])
    outcomes=[{k:row[k] for k in ('title','status','reason','evidence_ids','skill_id') if k in row}
              for row in candidates[:8]]
    actions=[{k:row[k] for k in ('title','success_metric','due','evidence_ids') if k in row}
             for row in result.get('actions',[])[:4]]
    content={'summary':result.get('summary',''),'scope':filters,'candidates':outcomes,
             'checks':actions,'verification':'待复核','lesson':'沿历史取证路径核查本次数据',
             'source_revision':result['version'],
             'knowledge_refs':[card['id'] for card in result.get('knowledge_matches',[])]}
    delta=result['sales']['delta']
    _remember(c,{'id':key,'kind':'diagnosis','title':'归因经验 · '+case['question'][:35],
                 'scenario':case['scenario'],'category':filters.get('category1','全部'),
                 'symptom':'drop' if delta<0 else 'growth' if delta>0 else 'any',
                 'content':content,'source_id':case['id'],'status':'tentative',
                 'valid_from':TODAY,'valid_until':(date.fromisoformat(TODAY)+timedelta(days=30)).isoformat()},old=old)


def versions(c, scenario, memory_id):
    if scenario not in SCENARIOS:
        raise ValueError('请在门店工作区查看记忆')
    current=c.execute('SELECT * FROM memories WHERE id=? AND store_id=? AND scenario IN (?,?)',
                      (memory_id,STORE_ID,scenario,STORE_SCOPE)).fetchone()
    if not current:
        raise ValueError('找不到当前门店情境的记忆')
    old=c.execute('SELECT payload FROM memory_versions WHERE id=? ORDER BY version DESC LIMIT 30',(memory_id,))
    return [dict(current),*(json.loads(row[0]) for row in old)]


def draft_from_text(text):
    match=re.match(r'^记住(?:我的|门店)?(经营目标|目标|提醒偏好|偏好|待跟进)[：:，, ]*',text)
    if not match:
        return None
    kind={'经营目标':'goal','目标':'goal','提醒偏好':'preference','偏好':'preference','待跟进':'followup'}[match[1]]
    return {'kind':kind,'note':text[match.end():].strip()}


def _owner_details(data, kind):
    title=str(data.get('title') or '').strip()
    note=str(data.get('note') or '').strip()
    if not 1<=len(title)<=60 or not 1<=len(note)<=1000:
        raise ValueError('请填写标题（最多60字）和内容（最多1000字）')
    scope={'category1':str(data.get('category') or '全部'),'channel':str(data.get('channel') or '全部')}
    primary=date.fromisoformat(str(data.get('valid_from') or TODAY)).isoformat()
    until=date.fromisoformat(str(data.get('valid_until') or OPEN_ENDED)).isoformat()
    if until<primary:
        raise ValueError('有效期结束日不能早于开始日')
    content={'summary':note,'source':'店主设置','scope':scope}
    if kind=='followup':
        due_day=date.fromisoformat(str(data.get('due_day') or '')).isoformat()
        match=re.fullmatch(r'(\d{2}):(\d{2})',str(data.get('due_time') or ''))
        if not match or int(match[1])>23 or int(match[2])>59 or not primary<=due_day<=until:
            raise ValueError('请填写有效期内的跟进日期与时点')
        content.update(due_day=due_day,due_minute=int(match[1])*60+int(match[2]),
                       verify_metric=str(data.get('verify_metric') or '').strip()[:200])
    return title,scope,primary,until,content


def _valid_scope(c, scope):
    channels=json.loads(c.execute('SELECT channels FROM store_profiles WHERE store_id=?',(STORE_ID,)).fetchone()[0])
    if scope['channel'] not in (*channels,'全部'):
        raise ValueError('请选择有效渠道')
    if scope['category1']!='全部' and not c.execute('SELECT 1 FROM products WHERE category1=?',(scope['category1'],)).fetchone():
        raise ValueError('请选择有效品类')


def profile(c, scenario):
    if scenario not in SCENARIOS:
        return None
    row=c.execute('SELECT * FROM store_profiles WHERE store_id=?',(STORE_ID,)).fetchone()
    return {**dict(row),'channels':json.loads(row['channels'])} if row else None


def list_memories(c, scenario):
    if scenario not in SCENARIOS:
        return []
    return [dict(row) for row in c.execute(
        '''SELECT * FROM memories WHERE store_id=? AND scenario IN (?,?)
           ORDER BY rowid DESC LIMIT 100''',(STORE_ID,scenario,STORE_SCOPE))]


def create_owner_memory(c, scenario, data):
    if scenario not in SCENARIOS or data.get('kind') not in OWNER_KINDS:
        raise ValueError('请选择经营目标、提醒偏好或待跟进')
    kind=data['kind']
    title,scope,start,end,content=_owner_details(data,kind)
    _valid_scope(c,scope)
    namespace=scenario if kind=='followup' else STORE_SCOPE
    if c.execute('''SELECT 1 FROM memories WHERE store_id=? AND scenario=? AND kind=? AND title=?
                    AND status IN ('active','verified','tentative') AND valid_until>=? AND valid_from<=?''',
                 (STORE_ID,namespace,kind,title,start,end)).fetchone():
        raise ValueError('同一期间已有相同标题的记忆，请维护原条目')
    memory_id='mem:owner_'+uuid4().hex[:14]
    return _remember(c,{'id':memory_id,'kind':kind,'title':title,'scenario':namespace,
                       'category':scope['category1'],'symptom':'any','content':content,'source_id':memory_id,
                       'status':'active','valid_from':start,'valid_until':end})


def review(c, scenario, data):
    old=c.execute('SELECT * FROM memories WHERE id=? AND store_id=? AND scenario IN (?,?)',
                  (data.get('id'),STORE_ID,scenario,STORE_SCOPE)).fetchone()
    if not old or scenario not in SCENARIOS:
        raise ValueError('记忆不存在或不属于当前情境')
    if data.get('expected_version')!=old['version']:
        raise ValueError('记忆已更新，请刷新后再保存')
    if old['status']=='retracted':
        raise ValueError('已更正的旧记录保留在历史中')
    kind=old['kind']
    allowed = {'active','archived','completed'} if kind=='followup' else (
              {'active','archived'} if kind in OWNER_KINDS or kind=='daily' else
              {'active','verified','tentative','archived'})
    status=data.get('status',old['status'])
    if status not in allowed:
        raise ValueError('请选择合适的记忆状态')
    row={**dict(old),'content':_content(old),'status':status}
    if kind in OWNER_KINDS and 'title' in data:
        if not data.get('valid_from'):
            data={**data,'valid_from':old['valid_from']}
        title,scope,start,end,content=_owner_details(data,kind)
        _valid_scope(c,scope)
        collision=c.execute('''SELECT 1 FROM memories WHERE store_id=? AND scenario=? AND kind=? AND title=?
                   AND id!=? AND status IN ('active','verified','tentative')
                   AND valid_until>=? AND valid_from<=?''',
                   (STORE_ID,old['scenario'],kind,title,old['id'],start,end)).fetchone()
        if collision:
            raise ValueError('同一期间已有相同标题的记忆')
        row.update(title=title,category=scope['category1'],valid_from=start,valid_until=end,content=content)
    elif kind not in OWNER_KINDS:
        until=date.fromisoformat(data.get('valid_until') or old['valid_until']).isoformat()
        note=str(data.get('note') or '').strip()[:1000]
        if until<old['valid_from']:
            raise ValueError('有效期不能早于记录日期')
        if status=='verified' and not note:
            raise ValueError('请填写核验依据')
        row['valid_until']=until
        row['content'].update(review_note=note)
        if kind=='diagnosis':
            row['content']['verification']='店主已核验' if status=='verified' else '待复核'
    if kind=='followup':
        note=str(data.get('outcome') or '').strip()[:1000]
        if status=='completed' and not note:
            raise ValueError('请记录复查结果')
        row['content']['outcome']=note
    return _remember(c,row,old=old)


def _active(c, scenario, kinds, start, end):
    if scenario not in SCENARIOS:
        return []
    placeholders=','.join('?' for _ in kinds)
    return c.execute(f'''SELECT * FROM memories WHERE store_id=? AND scenario IN (?,?)
        AND kind IN ({placeholders}) AND status IN ('active','verified','tentative')
        AND valid_from<=? AND valid_until>=? ORDER BY rowid DESC''',
        (STORE_ID,scenario,STORE_SCOPE,*kinds,end,start)).fetchall()


def _scope(row, content):
    scope={k:v for k,v in content.get('scope',{}).items() if k in SCOPE_KEYS and v not in ('','全部',None)}
    if 'category1' not in scope and row['category']!='全部':
        scope['category1']=row['category']
    return scope


def _match(wanted, actual):
    return all(actual.get(k,v)==v for k,v in wanted.items())


def recall_experiences(c, scenario, *, symptom='any', filters=None, exclude_case=None, limit=3):
    wanted=filters or {}
    hits=[]
    for row in _active(c,scenario,('diagnosis',),TODAY,TODAY):
        if row['source_id']==exclude_case or symptom!='any' and row['symptom'] not in ('any',symptom):
            continue
        content=_content(row)
        actual=_scope(row,content)
        if not _match(wanted,actual):
            continue
        rank=(sum(actual.get(k)==v for k,v in wanted.items()),row['status']=='verified',row['updated_at'])
        signature=tuple(sorted({(c.get('skill_id') or c.get('skill'),c.get('status'))
                                for c in content.get('candidates',[]) if c.get('skill_id') or c.get('skill')}))
        pattern=(row['symptom'],tuple(sorted(actual.items())),signature or (row['source_id'],))
        hits.append((rank,pattern,{**dict(row),'match':'同门店同情境','scope':actual,
                                  'source_revision':content.get('source_revision'),'related_case_refs':[]}))
    hits.sort(key=lambda item:item[0],reverse=True)
    groups={}
    for _,pattern,row in hits:
        if pattern not in groups:
            groups[pattern]=row
        elif len(groups[pattern]['related_case_refs'])<4:
            groups[pattern]['related_case_refs'].append({'id':row['source_id'],'revision':row['source_revision']})
    return list(groups.values())[:limit]


def _summary(row,content):
    return {**{k:row[k] for k in ('id','kind','title','version','status','source_id','valid_from','valid_until')},
            'scope':_scope(row,content),'text':(content.get('summary') or content.get('fact') or '')[:260]}


def recall(c,scenario,purpose,*,period=None,minute=870,filters=None,question='',exclude_case=None,target_day=None):
    from .tools import scope
    if scenario not in SCENARIOS:
        return {}
    filters={k:v for k,v in (filters or {}).items() if k in SCOPE_KEYS and v not in ('','全部',None)}
    if filters.get('product') and 'category1' not in filters:
        category=c.execute('SELECT category1,category2 FROM products WHERE name=?',(filters['product'],)).fetchone()
        if category:
            filters={**filters,**dict(category)}
    window=scope(period,minute) if period else None
    store_profile=profile(c,scenario)
    policies=[]
    policy_day=target_day or TODAY
    for row in _active(c,scenario,('goal','preference'),policy_day,policy_day):
        content=_content(row); actual=_scope(row,content)
        # A narrowed policy only applies when its scope is known.
        if all(filters.get(k)==v for k,v in actual.items()):
            policies.append(_summary(row,content))
    facts=[]
    if window and purpose=='attribution':
        start_day,end_day=window['current'][0],window['current'][-1]
        for row in _active(c,scenario,('daily',),start_day,end_day):
            event=c.execute("""SELECT day,start_minute,end_minute,available_minute FROM onsite
                              WHERE id=? AND scenario=? AND status IN ('active','resolved')""",
                            (row['source_id'],scenario)).fetchone()
            if not event:
                continue
            right=window['end'] if event['day']==end_day else 1320
            if (event['day']==TODAY and event['available_minute']>minute or
                    not window['start']<event['end_minute'] or not event['start_minute']<right):
                continue
            content=_content(row)
            if _match(filters,_scope(row,content)):
                facts.append({**_summary(row,content),'day':event['day'],
                              'start':event['start_minute'],'end':min(event['end_minute'],right)})
    symptom='drop' if any(word in question for word in ('下降','下跌','下滑','掉了','变少')) else (
            'growth' if any(word in question for word in ('增长','上涨','提升','变多')) else 'any')
    experiences=recall_experiences(c,scenario,symptom=symptom,filters=filters,exclude_case=exclude_case) if purpose=='attribution' else []
    followups=[]
    for row in _active(c,scenario,('followup',),policy_day,policy_day):
        content=_content(row)
        if _match(filters,_scope(row,content)) and content.get('due_day') and content['due_day']<=policy_day:
            due=(content['due_day'],content['due_minute'])<=(TODAY,minute)
            if purpose=='proactive' and not due:
                continue
            followups.append({**_summary(row,content),'due_day':content['due_day'],'due_minute':content['due_minute'],
                              'due':due,'verify_metric':content.get('verify_metric','')})
    return {'purpose':purpose,'store_id':STORE_ID,'scenario':scenario,'filters':filters,'as_of':minute,
            'profile':store_profile,'policies':policies[:4],'facts':facts[:5],'experiences':experiences,'followups':followups[:4]}


def recall_refs(context):
    return {key:[{'id':row['id'],'version':row['version'],'source_id':row['source_id']}
                 for row in context.get(key,[])]
            for key in ('policies','facts','experiences','followups')}
