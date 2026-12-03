import json,threading,time,traceback
from http.server import ThreadingHTTPServer,SimpleHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import date,timedelta,datetime,timezone
from .db import ROOT,TODAY,SCENARIOS,connect,init,setting,set_setting,dump
from .tools import query_sales,ad_performance,get_events,PERIODS,DIMENSIONS,TOOL_CATALOG
from .skills import install_skills,CATALOG
from .agent import now,uid,audit,poll,daily,parse_scope,save_revision
from .model_gateway import SLOTS

WRITE_LOCK=threading.RLock()
POLL_INTERVAL_SECONDS=300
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
    memory={'fact':note,'type':typ,'start':start,'end':end,'source':'店主确认','day':day,'verification':'现场事实；不自动证明因果'}
    c.execute('INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('mem:'+id,'daily','经营事实 · '+note[:25],scenario,cat,'any',dump(memory),id,'active',day,day,1))
    audit(c,'onsite',id,'create',data);return {'id':id}

def get_api(path,q):
    with connect() as c:
        sc=setting(c,'scenario');minute=int(setting(c,'minute'))
        if path=='/api/state':
            return {'scenario':sc,'scenarios':SCENARIOS,'minute':minute,'day':TODAY,'auto':setting(c,'auto')=='true','periods':PERIODS,'dimensions':DIMENSIONS,'categories':sorted({r[0] for r in c.execute('SELECT DISTINCT category1 FROM products')}),'channels':['店内收银','自有小程序','美团外卖','抖音到店'],'products':[dict(r) for r in c.execute('SELECT * FROM products')],'model':'not_configured','skills':[{'name':s['name'],'title':s['title']} for s in CATALOG],'counts':{'orders':c.execute('SELECT COUNT(*) FROM orders').fetchone()[0],'days':64}}
        if path=='/api/dashboard':
            p=q.get('period',['today'])[0];s=query_sales(c,sc,p,minute=minute)
            r=c.execute("SELECT payload FROM runs WHERE kind='poll' AND scenario=? ORDER BY created_at DESC,rowid DESC LIMIT 1",(sc,)).fetchone()
            return {'sales':s,'ads':ad_performance(c,sc,minute),'events':get_events(c,sc,'today',minute=minute),'poll':json.loads(r[0]) if r else None,'actions':[dict(r) for r in c.execute("SELECT a.* FROM actions a JOIN cases k ON k.id=a.case_id WHERE k.scenario=? AND a.status IN ('pending','review') ORDER BY a.rowid DESC LIMIT 12",(sc,))]}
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
        if path=='/api/memories':return [dict(r) for r in c.execute('SELECT * FROM memories ORDER BY rowid DESC LIMIT 100')]
        if path=='/api/registry':return {'tools':TOOL_CATALOG,'skills':CATALOG,'model_slots':SLOTS}
        if path=='/api/conversations':return [dict(r) for r in c.execute('SELECT * FROM conversations WHERE scenario=? ORDER BY updated_at DESC,rowid DESC',(sc,))]
        if path=='/api/conversation':
            from .chat import read_thread
            return read_thread(c,q.get('id',[''])[0])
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
            if not r:raise ValueError('轮询记录不存在')
            return json.loads(r[0])
        raise ValueError('未知接口')

def mutate(path,data):
    request_id=data.get('request_id')
    if not isinstance(request_id,str) or not 6<=len(request_id)<=100:raise ValueError('缺少有效请求编号')
    request_key=path+':'+request_id
    with WRITE_LOCK,connect() as c:
        found=c.execute('SELECT payload FROM runs WHERE request_key=?',(request_key,)).fetchone()
        if found:return json.loads(found[0])
        sc=setting(c,'scenario')
        if path=='/api/chat/new':
            from .chat import new_thread,read_thread
            result=read_thread(c,new_thread(c,sc))
        elif path=='/api/daily/schedule':
            from .daily_data import update_schedule
            result=update_schedule(c,data)
        elif path=='/api/chat':
            from .chat import respond
            result=respond(c,sc,data)
        elif path=='/api/control':
            if 'scenario' in data:
                if data['scenario'] not in SCENARIOS:raise ValueError('未知演示情境')
                set_setting(c,'scenario',data['scenario']);sc=data['scenario']
            if 'minute' in data:
                n=int(data['minute'])
                if not 480<=n<=1439:raise ValueError('回放时点须在08:00到23:59之间')
                set_setting(c,'minute',n)
            if 'auto' in data:set_setting(c,'auto','true' if data['auto'] is True else 'false')
            result={'ok':True}
        elif path=='/api/poll':result=poll(c,sc,'manual:'+request_id)
        elif path=='/api/daily':result=daily(c,sc,data.get('period','yesterday'),'daily:'+request_id)
        elif path=='/api/fact':result=add_fact(c,data,sc)
        elif path=='/api/fact/resolve':
            r=c.execute('SELECT * FROM onsite WHERE id=? AND scenario=?',(data.get('id'),sc)).fetchone()
            if not r:raise ValueError('现场记录不存在')
            end=int(setting(c,'minute'))
            if end<=r['start_minute']:raise ValueError('恢复时点须晚于事件开始时点')
            c.execute("UPDATE onsite SET status='resolved',end_minute=?,version=version+1 WHERE id=?",(end,r['id']))
            mem=c.execute('SELECT * FROM memories WHERE source_id=?',(r['id'],)).fetchone()
            if mem:
                content=json.loads(mem['content']);content.update({'end':end,'resolution':'已恢复；是否恢复销售需继续观察'})
                c.execute('INSERT OR IGNORE INTO memory_versions VALUES(?,?,?)',(mem['id'],mem['version'],dump(dict(mem))))
                c.execute('UPDATE memories SET content=?,version=version+1 WHERE id=?',(dump(content),mem['id']))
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
                        c.execute("UPDATE onsite SET status='retracted',version=version+1 WHERE id=?",(fid,));c.execute("UPDATE memories SET status='retracted',version=version+1 WHERE source_id=?",(fid,))
                fact=add_fact(c,data,case['scenario'],case);audit(c,'case',case['id'],'owner_fact',fact)
            result=save_revision(c,require_case(c,case['id']))
        elif path=='/api/case/recheck':result=save_revision(c,require_case(c,data.get('case_id')))
        elif path=='/api/action':
            if data.get('status') not in ('pending','done','stopped'):raise ValueError('行动状态无效')
            if not c.execute('SELECT 1 FROM actions WHERE id=?',(data.get('id'),)).fetchone():raise ValueError('行动不存在')
            c.execute('UPDATE actions SET status=?,note=? WHERE id=?',(data['status'],str(data.get('note',''))[:1000],data['id']));audit(c,'action',data['id'],data['status'],data);result={'ok':True}
        elif path=='/api/memory':
            r=c.execute('SELECT * FROM memories WHERE id=?',(data.get('id'),)).fetchone()
            if not r:raise ValueError('经验不存在')
            if data.get('expected_version')!=r['version']:raise ValueError('经验已更新，请刷新')
            status=data.get('status',r['status']);until=data.get('valid_until',r['valid_until']);date.fromisoformat(until)
            if until<r['valid_from']:raise ValueError('有效期不能早于事实起始日；不再适用请选择停用')
            if status not in ('active','tentative','verified','archived','retracted'):raise ValueError('经验状态无效')
            note=str(data.get('note','')).strip()
            if status=='verified' and not note:raise ValueError('请填写验证结果，不能只标记已验证')
            content=json.loads(r['content']);content['review_note']=note;content['verification']='店主已核验' if status=='verified' else '待复核'
            c.execute('INSERT OR IGNORE INTO memory_versions VALUES(?,?,?)',(r['id'],r['version'],dump(dict(r))))
            c.execute('UPDATE memories SET status=?,valid_until=?,content=?,version=version+1 WHERE id=?',(status,until,dump(content),r['id']));audit(c,'memory',r['id'],'review',data);result={'ok':True}
        else:raise ValueError('未知操作')
        c.execute('INSERT INTO runs VALUES(?,?,?,?,?,?)',(uid('request'),'request',sc,request_key,now(),dump(result)))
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


def scheduler(stop):
    last_wall=0
    while not stop.wait(2):
        try:
            with WRITE_LOCK,connect() as c:
                sc=setting(c,'scenario');minute=int(setting(c,'minute'));slot=f'{sc}:{minute//5}'
                if setting(c,'auto')=='true' and (slot!=setting(c,'last_slot') or time.monotonic()-last_wall>=POLL_INTERVAL_SECONDS):
                    poll(c,sc,'scheduled:'+slot+':'+str(int(time.time())//POLL_INTERVAL_SECONDS),'scheduled');set_setting(c,'last_slot',slot);last_wall=time.monotonic()
                scheduled_daily(c)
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
        try:
            length=int(self.headers.get('Content-Length',0))
            if not 0<length<65536:raise ValueError('请求体大小不合法')
            data=json.loads(self.rfile.read(length))
            if not isinstance(data,dict):raise ValueError('请求格式不合法')
            self.json_response(mutate(urlparse(self.path).path,data))
        except (ValueError,TypeError,KeyError) as e:self.json_response({'error':str(e)},400)
        except Exception:traceback.print_exc();self.json_response({'error':'操作未完成，请重试；不要重复确认事实'},500)

def main(port=18765,open_browser=False):
    init();install_skills();stop=threading.Event();threading.Thread(target=scheduler,args=(stop,),daemon=True).start()
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    print(f'茶间经营助手 http://127.0.0.1:{port} · 模拟数据 · 模型待接入',flush=True)
    if open_browser:
        import webbrowser
        webbrowser.open(f'http://127.0.0.1:{port}')
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:stop.set();server.server_close()
