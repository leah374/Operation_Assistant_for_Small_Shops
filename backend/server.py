import json,re,threading,time,traceback
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import date,timedelta,datetime,timezone
from .db import ROOT,TODAY,SCENARIOS,connect,init,setting,set_setting,dump
from .tools import PERIODS,DIMENSIONS,TOOL_CATALOG
from .skills import install_skills,CATALOG
from .agent import now,uid,audit,poll,daily,parse_scope,save_revision
from .model_gateway import SLOTS
from .live_board import dashboard_snapshot
from .external_feed import PUBLIC_SCOPE
from . import assistant_shortcuts,wind_preferences,shop_memory,knowledge_base,wind_daily

WRITE_LOCK=threading.RLock()
poll_activity={}


def run_poll(c, scenario, request_key, trigger='manual'):
    activity_id=uid('scan')
    poll_activity[scenario]={'id':activity_id,'phase':'running','trigger':trigger}
    try:
        result=poll(c,scenario,request_key,trigger)
    except Exception:
        poll_activity[scenario]={'id':activity_id,'phase':'failed','trigger':trigger}
        raise
    poll_activity[scenario]={'id':activity_id,'phase':'finished','trigger':trigger,'run_id':result['id']}
    if setting(c,'auto')=='true':
        set_setting(c,'poll_due_at',int(time.time())+60*int(setting(c,'poll_interval_minutes')))
    return result

def proactive_settings(c):
    return {'enabled':setting(c,'auto')=='true',
            'interval_minutes':int(setting(c,'poll_interval_minutes')),
            'next_due_at':int(setting(c,'poll_due_at')) or None}


def save_proactive_settings(c, data):
    if 'interval_minutes' in data:
        interval=data['interval_minutes']
        if type(interval) is not int or not 1<=interval<=240:
            raise ValueError('后台扫描间隔须为 1 到 240 分钟的整数')
        set_setting(c,'poll_interval_minutes',interval)
    if 'enabled' in data:
        if type(data['enabled']) is not bool:
            raise ValueError('请选择是否开启主动提醒')
        set_setting(c,'auto','true' if data['enabled'] else 'false')
    config=proactive_settings(c)
    set_setting(c,'poll_due_at',int(time.time())+60*config['interval_minutes'] if config['enabled'] else 0)
    return proactive_settings(c)


def require_case(c,id):
    r=c.execute('SELECT * FROM cases WHERE id=?',(id,)).fetchone()
    if not r:raise ValueError('诊断不存在')
    return dict(r)

def add_fact(c,data,scenario,case=None):
    typ=data.get('type','unknown');allowed={'supply','supply_clear','channel_pause','promotion','service','district','unknown','none'}
    if typ not in allowed:raise ValueError('请选择事实类型')
    start=int(data.get('start',720));end=int(data.get('end',960))
    if not 0<=start<end<=1440:raise ValueError('结束时间必须晚于开始时间，且在同一营业日内')
    cat=data.get('category','全部');channel=data.get('channel','全部');note=str(data.get('note','')).strip()[:1000]
    if not note:raise ValueError('请填写具体情况；不清楚可以填写“记不清”')
    id=uid('fact');day=data.get('day',TODAY);date.fromisoformat(day)
    if day>TODAY:raise ValueError('实际经营事实不能晚于回放日期')
    minute=case['as_of'] if case else int(setting(c,'minute'))
    if day==TODAY and start>=minute:raise ValueError('尚未发生的情况请等待发生后再记录，不作为当前事实')
    categories={'全部'}|{r[0] for r in c.execute('SELECT DISTINCT category1 FROM products')}
    if cat not in categories or channel not in ('全部','店内收银','自有小程序','美团外卖','抖音到店'):raise ValueError('事实的品类或渠道无效')
    c.execute('INSERT INTO onsite VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(id,scenario,day,start,end,cat,channel,typ,note,'active',now(),minute,1))
    shop_memory.record_fact(c,{'id':id,'note':note,'type':typ,'day':day,'category':cat,'channel':channel,
                              'start_minute':start,'end_minute':end,'available_minute':minute},scenario=scenario)
    audit(c,'onsite',id,'create',data);return {'id':id}

def get_api(path,q):
    if path in ('/api/proactive/activity','/api/poll/activity'):
        return poll_activity.get(q.get('scenario',[''])[0],{})
    with connect() as c:
        if path=='/api/dashboard':
            c.execute('BEGIN')
        sc=setting(c,'scenario');minute=int(setting(c,'minute'))
        conversation_scope=PUBLIC_SCOPE if q.get('scope',[''])[0]=='public' else sc
        if path=='/api/state':
            shop=c.execute("SELECT name FROM store_profiles WHERE store_id='tea_001'").fetchone()
            return {'store_name':shop['name'],'scenario':sc,'scenarios':SCENARIOS,'minute':minute,'day':TODAY,'auto':setting(c,'auto')=='true','poll_interval_minutes':int(setting(c,'poll_interval_minutes')),'periods':PERIODS,'dimensions':DIMENSIONS,'categories':sorted({r[0] for r in c.execute('SELECT DISTINCT category1 FROM products')}),'channels':['店内收银','自有小程序','美团外卖','抖音到店'],'products':[dict(r) for r in c.execute('SELECT * FROM products')],'model':'not_configured','skills':[{'name':s['name'],'title':s['title']} for s in CATALOG],'counts':{'orders':c.execute('SELECT COUNT(*) FROM orders').fetchone()[0],'days':64}}
        if path=='/api/dashboard':
            return dashboard_snapshot(c,sc,minute,q.get('period',['today'])[0])
        if path=='/api/proactive/settings':
            return proactive_settings(c)
        if path=='/api/external/feed':
            mode=q.get('mode',['simulated'])[0]
            if mode not in ('public','simulated'):
                raise ValueError('未知的信息来源模式')
            return wind_daily.feed(c,mode,sc,minute,int(q.get('days',['30' if mode=='public' else '7'])[0]))
        if path=='/api/wind/sections':
            return wind_daily.settings(c)
        if path=='/api/assistant/shortcuts':
            return assistant_shortcuts.read(c,q.get('view',['board'])[0])
        if path=='/api/wind/sources':
            return wind_preferences.sources(c)
        if path=='/api/dailies':return [json.loads(r[0]) for r in c.execute("SELECT payload FROM runs WHERE kind='daily' AND scenario=? ORDER BY created_at DESC,rowid DESC LIMIT 20",(sc,))]
        if path=='/api/daily/schedule':
            from .daily_data import schedule
            return schedule(c)
        if path=='/api/daily/report':
            r=c.execute('SELECT payload FROM daily_report_versions WHERE id=?',(q.get('id',[''])[0],)).fetchone()
            if not r:raise ValueError('简报不存在')
            return json.loads(r[0])
        if path=='/api/daily/evidence':
            report_id=q.get('report_id',[''])[0];eid=q.get('evidence_id',[''])[0]
            if eid:
                r=c.execute('SELECT * FROM daily_evidence WHERE report_id=? AND id=?',(report_id,eid)).fetchone()
                if not r:raise ValueError('证据不存在')
                return {**dict(r),'payload':json.loads(r['payload'])}
            return [{'id':r['id'],'kind':r['kind'],'label':r['label']} for r in c.execute('SELECT id,kind,label FROM daily_evidence WHERE report_id=?',(report_id,))]
        if path=='/api/daily/model':
            from .bailian import configuration
            return configuration()
        if path=='/api/cases':return [dict(r) for r in c.execute('SELECT * FROM cases WHERE scenario=? ORDER BY updated_at DESC,rowid DESC',(sc,))]
        if path=='/api/case':
            case=require_case(c,q.get('id',[''])[0]);return {'case':case,'revisions':[json.loads(r[0]) for r in c.execute('SELECT payload FROM revisions WHERE case_id=? ORDER BY version DESC',(case['id'],))],'actions':[dict(r) for r in c.execute('SELECT * FROM actions WHERE case_id=? ORDER BY revision DESC',(case['id'],))]}
        if path=='/api/memories':return shop_memory.list_memories(c,conversation_scope)
        if path=='/api/memory/profile':return shop_memory.profile(c,conversation_scope)
        if path in ('/api/knowledge','/api/knowledge/article'):
            store_id=shop_memory.STORE_ID if conversation_scope in SCENARIOS else None
            if path=='/api/knowledge/article':
                return knowledge_base.article(q.get('id',[''])[0],store_id=store_id)
            category=q.get('category',['all'])[0]
            query=q.get('q',[''])[0].strip()
            if query:
                return knowledge_base.search(query,category=category,store_id=store_id)
            return {'articles':knowledge_base.articles(category,store_id=store_id),'categories':knowledge_base.CATEGORIES}
        if path=='/api/memory/versions':
            return shop_memory.versions(c,conversation_scope,q.get('id',[''])[0])
        if path=='/api/registry':return {'tools':TOOL_CATALOG,'skills':CATALOG,'model_slots':SLOTS}
        if path=='/api/conversations':return [dict(r) for r in c.execute('SELECT * FROM conversations WHERE scenario=? ORDER BY updated_at DESC,rowid DESC',(conversation_scope,))]
        if path=='/api/tasks':return [dict(r) for r in c.execute('SELECT * FROM tasks WHERE scenario=? ORDER BY updated_at DESC,rowid DESC LIMIT 100',(conversation_scope,))]
        if path=='/api/task':
            task=c.execute('SELECT * FROM tasks WHERE id=? AND scenario=?',(q.get('id',[''])[0],conversation_scope)).fetchone()
            if not task:raise ValueError('任务不存在')
            return {'task':dict(task),'events':[{'id':r['id'],'created_at':r['created_at'],'kind':r['kind'],'payload':json.loads(r['payload'])}
                                           for r in c.execute('SELECT * FROM task_events WHERE task_id=? ORDER BY id',(task['id'],))],
                    'messages':[{**dict(r),'payload':json.loads(r['payload'])}
                                for r in c.execute("""SELECT * FROM messages WHERE conversation_id=?
                                    AND json_extract(payload,'$.task_id')=? ORDER BY rowid""",
                                    (task['conversation_id'],task['id']))]}
        if path=='/api/langfuse/status':
            from .observability import status
            return status(c)
        if path=='/api/langfuse/traces':
            from .observability import traces
            return traces(c,task_id=q.get('task_id',[None])[0],run_id=q.get('run_id',[None])[0])
        if path=='/api/conversation':
            from .chat import read_thread
            thread=q.get('id',[''])[0]
            if not c.execute('SELECT 1 FROM conversations WHERE id=? AND scenario=?',(thread,conversation_scope)).fetchone():
                raise ValueError('对话不属于当前工作区')
            return read_thread(c,thread)
        if path=='/api/runs':return [json.loads(r[0]) for r in c.execute('SELECT payload FROM runs WHERE scenario=? AND kind IN (\'poll\',\'daily\') ORDER BY created_at DESC,rowid DESC LIMIT 20',(sc,))]
        if path=='/api/proactive/runs':
            return [{'id':r['id'],'created_at':r['created_at'],'scenario':r['scenario'],
                     'status':p['status'],'candidate_count':len(p.get('scanner',{}).get('candidates',[])),
                     'selected_event_ids':p.get('main_agent_trace',{}).get('selected_event_ids',[]),
                     'delivered':p.get('main_agent_trace',{}).get('delivered',False)}
                    for r in c.execute("SELECT id,created_at,scenario,payload FROM runs WHERE scenario=? AND kind='poll' ORDER BY rowid DESC LIMIT 50",(sc,))
                    for p in [json.loads(r['payload'])]]
        if path=='/api/proactive/run':
            r=c.execute("SELECT payload FROM runs WHERE id=? AND scenario=? AND kind='poll'",(q.get('id',[''])[0],sc)).fetchone()
            if not r:raise ValueError('后台扫描记录不存在')
            return json.loads(r[0])
        raise ValueError('未知接口')

def mutate(path,data):
    request_id=data.get('request_id')
    if not isinstance(request_id,str) or not 6<=len(request_id)<=100:raise ValueError('缺少有效请求编号')
    request_key=path+':'+request_id
    context=data.get('context')
    if path=='/api/chat' and data.get('command')=='ask' and (
        data.get('scope')=='public' or isinstance(context,dict) and context.get('wind_workspace') is True
    ):
        match=re.fullmatch(r'(?:帮我)?(?:搜索|查找|查)风向[\s：:]+(.+)',str(data.get('text','')).strip())
        if match:
            data={**data,'command':'wind_search','query':match[1].strip(' 「」？?')}
    search_requested=path=='/api/wind/search' or path=='/api/chat' and data.get('command')=='wind_search'
    if search_requested:
        mode=data.get('mode') if path=='/api/wind/search' else 'public' if data.get('scope')=='public' else 'simulated'
        with connect() as c:
            scenario=setting(c,'scenario');minute=int(setting(c,'minute'))
            if path=='/api/chat':
                found=c.execute('SELECT payload FROM runs WHERE request_key=?',(request_key,)).fetchone()
                if found:
                    return json.loads(found[0])
                scope=PUBLIC_SCOPE if mode=='public' else scenario
                thread=data.get('conversation_id')
                if thread and not c.execute('SELECT 1 FROM conversations WHERE id=? AND scenario=?',(thread,scope)).fetchone():
                    raise ValueError('对话与当前门店不匹配')
        found=wind_daily.lookup(data.get('query'),scenario,minute,mode)
        if path=='/api/wind/search':
            return found
        data={**data,'wind_results':found}
    started_at=datetime.now(timezone.utc).isoformat()
    with WRITE_LOCK,connect() as c:
        found=c.execute('SELECT payload FROM runs WHERE request_key=?',(request_key,)).fetchone()
        if found:return json.loads(found[0])
        sc=setting(c,'scenario')
        if path in ('/api/chat','/api/chat/new') and data.get('scope')=='public':
            sc=PUBLIC_SCOPE
        if path=='/api/chat/new':
            from .chat import new_thread,read_thread
            result=read_thread(c,new_thread(c,sc))
        elif path=='/api/assistant/shortcuts':
            result=assistant_shortcuts.change(c,data)
        elif path=='/api/wind/sections':
            result=wind_daily.save_settings(c,data)
        elif path=='/api/wind/pins':
            result=wind_daily.set_pin(c,sc,int(setting(c,'minute')),data)
        elif path=='/api/wind/sources':
            result=wind_preferences.edit_source(c,data)
        elif path=='/api/wind/favorites':
            result=wind_preferences.favorite(c,sc,int(setting(c,'minute')),data)
        elif path=='/api/daily/schedule':
            from .daily_data import update_schedule
            result=update_schedule(c,data)
        elif path=='/api/chat':
            from .chat import respond
            if 'shortcut_id' in data:
                data=assistant_shortcuts.chat_request(c,sc,data)
            else:
                data.pop('shortcut_title',None)
            result=respond(c,sc,data)
        elif path=='/api/control':
            if 'scenario' in data:
                if data['scenario'] not in SCENARIOS:raise ValueError('未知演示情境')
                set_setting(c,'scenario',data['scenario']);sc=data['scenario']
            if 'minute' in data:
                n=int(data['minute'])
                if not 480<=n<=1439:raise ValueError('回放时点须在08:00到23:59之间')
                set_setting(c,'minute',n)
            # Compatibility for clients that used the old scheduler arguments.
            legacy={target:data[source] for source,target in
                    (('auto','enabled'),('poll_interval_minutes','interval_minutes')) if source in data}
            if legacy:
                save_proactive_settings(c,legacy)
            result={'ok':True}
        elif path=='/api/proactive/settings':
            result=save_proactive_settings(c,data)
        elif path=='/api/poll':result=run_poll(c,sc,'manual:'+request_id)
        elif path=='/api/daily':result=daily(c,sc,data.get('period','yesterday'),'daily:'+request_id)
        elif path=='/api/fact':result=add_fact(c,data,sc)
        elif path=='/api/fact/resolve':
            r=c.execute('SELECT * FROM onsite WHERE id=? AND scenario=?',(data.get('id'),sc)).fetchone()
            if not r:raise ValueError('现场记录不存在')
            end=int(setting(c,'minute'))
            if end<=r['start_minute']:raise ValueError('恢复时点须晚于事件开始时点')
            c.execute("UPDATE onsite SET status='resolved',end_minute=?,version=version+1 WHERE id=?",(end,r['id']))
            shop_memory.update_fact_record(c,r['id'],end=end)
            result={'ok':True};audit(c,'onsite',r['id'],'resolve',data)
        elif path=='/api/cases':
            question=str(data.get('question','')).strip()
            if not question or len(question)>1500:raise ValueError('请填写1到1500字的问题')
            filters=data.get('filters',{});period,filters=parse_scope(question,data.get('period'),filters)
            if period and period not in PERIODS:raise ValueError('未知周期')
            if not isinstance(filters,dict) or set(filters)-set(DIMENSIONS) or any(not isinstance(v,str) for v in filters.values()):raise ValueError('筛选字段不合法')
            id=uid('case');c.execute('INSERT INTO cases VALUES(?,?,?,?,?,?,?,?,?,?)',(id,sc,question,period,dump(filters),'created',0,now(),now(),int(setting(c,'minute'))));result=save_revision(c,require_case(c,id))
        elif path=='/api/case/reply':
            case=require_case(c,data.get('case_id'));last=json.loads(c.execute('SELECT payload FROM revisions WHERE case_id=? ORDER BY version DESC LIMIT 1',(case['id'],)).fetchone()[0])
            if data.get('expected_version')!=case['revision']:raise ValueError('诊断已更新，请刷新后再提交')
            if last['status']=='awaiting_scope':
                period=data.get('period')
                if period not in PERIODS:raise ValueError('请选择分析周期')
                c.execute('UPDATE cases SET period=? WHERE id=?',(period,case['id']))
            else:
                # 修改同一诊断的补充事实时撤回旧记录，保留审计与历史诊断。
                prior=c.execute("SELECT payload FROM audit WHERE entity='case' AND entity_id=? AND action='owner_fact'",(case['id'],)).fetchall()
                for p in prior:
                    fid=json.loads(p[0])['id'];old=c.execute('SELECT * FROM onsite WHERE id=?',(fid,)).fetchone()
                    family={'supply','supply_clear','unknown'}
                    same_type=old and (old['type']==data.get('type') or old['type'] in family and data.get('type') in family)
                    if same_type and old['day']==data.get('day',TODAY) and data.get('category','全部') in ('全部',old['category']) and data.get('channel','全部') in ('全部',old['channel']):
                        c.execute("UPDATE onsite SET status='retracted',version=version+1 WHERE id=?",(fid,))
                        shop_memory.update_fact_record(c,fid,retracted=True)
                fact=add_fact(c,data,case['scenario'],case);audit(c,'case',case['id'],'owner_fact',fact)
            result=save_revision(c,require_case(c,case['id']))
        elif path=='/api/case/recheck':result=save_revision(c,require_case(c,data.get('case_id')))
        elif path=='/api/action/compare':
            from .tools import ToolRunner
            action=c.execute("SELECT a.case_id FROM actions a JOIN cases k ON k.id=a.case_id WHERE a.id=? AND k.scenario=?",
                             (data.get('id'),sc)).fetchone()
            if not action:raise ValueError('行动不存在或不属于当前情境')
            case=require_case(c,action['case_id'])
            runner=ToolRunner(c,sc,case['as_of'],case=case)
            runner.call('get_analysis_context')
            result=runner.call('compare_after_action',action_id=data['id'],minutes=data.get('minutes',30))
            if 'error' in result:raise ValueError(result['message'])
            audit(c,'action',data['id'],'compare',result)
        elif path=='/api/action':
            if data.get('status') not in ('pending','done','stopped'):raise ValueError('行动状态无效')
            if not c.execute("SELECT 1 FROM actions a JOIN cases k ON k.id=a.case_id WHERE a.id=? AND k.scenario=?",
                             (data.get('id'),sc)).fetchone():raise ValueError('行动不存在或不属于当前情境')
            c.execute('UPDATE actions SET status=?,note=? WHERE id=?',(data['status'],str(data.get('note',''))[:1000],data['id']))
            audit(c,'action',data['id'],data['status'],{**data,'replay_minute':int(setting(c,'minute'))});result={'ok':True}
        elif path=='/api/memory':
            saved=(shop_memory.review(c,sc,data) if data.get('id')
                   else shop_memory.create_owner_memory(c,sc,data))
            audit(c,'memory',saved['id'],'review' if data.get('id') else 'create',{'version':saved['version']})
            result={'ok':True,'id':saved['id'],'version':saved['version']}
        else:raise ValueError('未知操作')
        c.execute('INSERT INTO runs VALUES(?,?,?,?,?,?)',(uid('request'),'request',sc,request_key,now(),dump(result)))
        from . import observability
        if path=='/api/chat' and data.get('command')!='resume_task':
            observability.from_chat(c,result,request_key,sc,started_at)
        elif path=='/api/poll':
            observability.from_poll(c,result,request_key,started_at)
        elif path=='/api/daily':
            observability.from_daily(c,result,request_key,started_at=started_at)
        elif path in ('/api/cases','/api/case/reply','/api/case/recheck'):
            observability.enqueue(c,request_key,'attribution.direct',sc,run_id=result.get('case_id'),
                started_at=started_at,input={'path':path,'question':data.get('question')},
                output={'status':result.get('status'),'summary':result.get('summary')},
                steps=observability._tool_steps(result.get('trace')))
        return result

def scheduled_daily(c,wall=None):
    from .daily_data import schedule
    config=schedule(c)
    if not config['enabled']:return None
    wall=wall or datetime.now(timezone(timedelta(hours=8)))
    clock=int(setting(c,'minute')) if config['clock_mode']=='replay' else wall.hour*60+wall.minute
    hour,minute=map(int,config['trigger_time'].split(':'))
    if clock<hour*60+minute:return None
    sc=setting(c,'scenario');fire_day=TODAY if config['clock_mode']=='replay' else wall.date().isoformat()
    key=f'daily:{sc}:{fire_day}:{config["clock_mode"]}'
    if c.execute('SELECT 1 FROM daily_jobs WHERE job_key=?',(key,)).fetchone():return None
    result=daily(c,sc,'today','scheduled:'+key)
    c.execute('INSERT INTO daily_jobs VALUES(?,?,?)',(key,result['id'],now()))
    return result


def scheduled_proactive(c):
    config=proactive_settings(c)
    due=config['next_due_at']
    if not config['enabled'] or (due is not None and due>int(time.time())):
        return None
    from .observability import from_poll
    scenario=setting(c,'scenario')
    key=f'scheduled:proactive:{scenario}:{due or int(time.time())}'
    started_at=datetime.now(timezone.utc).isoformat()
    result=run_poll(c,scenario,key,'scheduled')
    from_poll(c,result,key,started_at)
    return result


def scheduler(stop):
    while not stop.wait(2):
        try:
            with WRITE_LOCK,connect() as c:
                scheduled_proactive(c)
                daily_started_at=datetime.now(timezone.utc).isoformat()
                report=scheduled_daily(c)
                if report:
                    from .observability import from_daily
                    from_daily(c,report,'scheduled:daily:'+report['id'],report.get('published_task_id'),daily_started_at)
        except Exception:traceback.print_exc()

class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*args,**kw):super().__init__(*args,directory=str(ROOT/'public'),**kw)
    def log_message(self,*args):pass
    def json_response(self,value,status=200):
        raw=dump(value).encode();self.send_response(status);self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers();self.wfile.write(raw)
    def do_GET(self):
        u=urlparse(self.path)
        if u.path.startswith('/api/'):
            try:self.json_response(get_api(u.path,parse_qs(u.query)))
            except ValueError as e:self.json_response({'error':str(e)},400)
            except Exception:traceback.print_exc();self.json_response({'error':'服务暂时不可用，请重试；已保存的诊断仍保留'},500)
        else:
            if '..' in u.path or u.path.startswith('/.'):self.send_error(404);return
            super().do_GET()
    def do_POST(self):
        origin=self.headers.get('Origin');host=self.headers.get('Host')
        if origin and origin not in ('http://'+str(host),'https://'+str(host)):self.json_response({'error':'拒绝跨站修改请求'},403);return
        data=None;path=urlparse(self.path).path;started_at=datetime.now(timezone.utc).isoformat()
        try:
            length=int(self.headers.get('Content-Length',0))
            if not 0<length<65536:raise ValueError('请求体大小不合法')
            data=json.loads(self.rfile.read(length))
            if not isinstance(data,dict):raise ValueError('请求格式不合法')
            self.json_response(mutate(path,data))
        except (ValueError,TypeError,KeyError) as e:
            trace_failure(path,data,started_at,type(e).__name__)
            self.json_response({'error':str(e)},400)
        except Exception as e:
            trace_failure(path,data,started_at,type(e).__name__)
            traceback.print_exc();self.json_response({'error':'操作未完成，请重试；不要重复确认事实'},500)

def trace_failure(path,data,started_at,error_type):
    if path not in ('/api/chat','/api/poll','/api/daily','/api/cases','/api/case/reply','/api/case/recheck'):
        return
    try:
        from .observability import enqueue
        data=data if isinstance(data,dict) else {}
        with connect() as c:
            sc=setting(c,'scenario')
            enqueue(c,path+':'+str(data.get('request_id') or uid('failed'))+':failed',
                    'failed.'+path.rsplit('/',1)[-1],sc,task_id=data.get('task_id'),
                    started_at=started_at,input={'path':path,'command':data.get('command')},
                    output={'status':'error','error_type':error_type})
    except Exception:
        pass

def main(port=18765,open_browser=False,alias_ports=()):
    init();install_skills();knowledge_base.validate()
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    aliases=[]
    try:
        for alias in dict.fromkeys(alias_ports):
            if alias!=port:
                aliases.append(ThreadingHTTPServer(('127.0.0.1',alias),Handler))
    except OSError:
        for listener in [server,*aliases]:
            listener.server_close()
        raise
    for listener in aliases:
        threading.Thread(target=listener.serve_forever,daemon=True).start()
    stop=threading.Event();threading.Thread(target=scheduler,args=(stop,),daemon=True).start()
    from .observability import worker
    threading.Thread(target=worker,args=(stop,),daemon=True).start()
    threading.Thread(target=wind_preferences.worker,args=(stop,),daemon=True).start()
    threading.Thread(target=wind_daily.worker,args=(stop,),daemon=True).start()
    print(f'门店经营助手 http://127.0.0.1:{port} · 模拟数据',flush=True)
    if open_browser:
        import webbrowser
        webbrowser.open(f'http://127.0.0.1:{port}')
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        stop.set()
        server.server_close()
        for listener in aliases:
            listener.shutdown()
            listener.server_close()
