import json, time
from datetime import date,timedelta
from .db import TODAY,SCENARIOS,setting
from .analysis_tools import CATALOG as ANALYSIS_TOOLS, P1
from .attribution_sources import EXTERNAL_TYPES, TOPICS, read_topic, read_topics
from .wind_planning import TOOLS as WIND_TOOLS

DIMENSIONS={'category1':'一级品类','category2':'二级品类','product':'商品','channel':'渠道','fulfillment':'履约方式','customer':'新老客','amount_band':'订单金额段','discount_class':'优惠方式','business':'业务场景','hour':'小时'}
DRINK_CATEGORIES = frozenset(('茶乳饮品', '鲜果饮品', '原叶茶'))
PERIODS={'hour':'近一小时','today':'今日截至回放时点','yesterday':'昨日全天','week':'近7天同期','month':'近28天同期'}
TOOL_CATALOG={
 'query_sales':{'description':'查询统一交易、可比基线与金额贡献','required':['period'],'properties':{'period':list(PERIODS),'filters':list(DIMENSIONS)}},
 'get_store_events':{'description':'获取营业、供给、活动、价格、服务及人工事实','required':['period']},
 'get_category_signals':{'description':'获取有时间地域边界的天气、日历、竞品、商圈、同行信号','required':['period']},
 'get_external_evidence':{'description':'读取经营风向里已发布的有来源证据及适用范围','required':['source_id']},
 'get_ad_performance':{'description':'按计划及素材聚合广告花费与平台归因售券额；不并入门店额','required':[],'properties':{'period':list(PERIODS)}},
 'get_funnel':{'description':'只返回同渠道同窗口的访问与订单口径核验','required':['period']},
 'get_footfall_forecast':{'description':'估算未来一小时营业时段的门店进店人次，返回历史参考、高峰与已知提醒','required':[]},
 'find_similar_cases':{'description':'按门店场景、症状、品类和有效期检索经验；不可代替当期证据','required':['symptom']},
 'search_business_knowledge':{'description':'分别用关键词和语义向量召回经营资料段落，再融合排序','required':['question']},
 'load_skill':{'description':'加载排查方法和反证规则','required':['name']}}
TOOL_CATALOG.update({name:{'description':desc,'required':args,'priority':'P1' if name in P1 else 'P0',
                           'scope':'diagnosis','runtime_only':name in {'save_analysis_step','request_owner_clarification'}}
                     for name,(desc,args) in ANALYSIS_TOOLS.items()})

TOOL_CATALOG.update({name:{'description':'按已知时点读取'+topic[1],'required':['period'],
                           'scope':'diagnosis'} for name,topic in TOPICS.items()})
TOOL_CATALOG['scan_external_signals']={'description':'按同一时点批量核对外部来源，展开相关背景正文',
                                       'required':['period'],'scope':'diagnosis'}
TOOL_CATALOG.update({name:{'description':description,'required':['question','sources'],'scope':'wind'}
                     for name,description in WIND_TOOLS.items()})

def scope(period,minute):
    if period not in PERIODS: raise ValueError('请选择有效分析周期')
    today=date.fromisoformat(TODAY)
    if period=='yesterday': current=[(today-timedelta(days=1)).isoformat()];start,end=480,1320
    elif period in ('week','month'):current=[(today-timedelta(days=i)).isoformat() for i in range(6 if period=='week' else 27,-1,-1)];start,end=480,minute
    else:current=[TODAY];start,end=(max(480,minute-60),minute) if period=='hour' else (480,minute)
    if period in ('week','month'):
        length=len(current);samples=[[(date.fromisoformat(d)-timedelta(days=length)).isoformat() for d in current]]
    else:samples=[[(date.fromisoformat(current[0])-timedelta(days=i*7)).isoformat()] for i in range(1,5)]
    return {'period':period,'current':current,'samples':samples,'start':start,'end':end,'as_of':minute}

def ledger(c,scenario,days,start,end,minute,period):
    result=[]
    for index,day in enumerate(days):
        # 周/月的最后一天与对照周期最后一天均截至相同时点。
        cutoff=end if period not in ('week','month') or index==len(days)-1 else 1320
        sc=scenario if day==TODAY else 'base'
        rows=c.execute('''SELECT o.*,l.id line_id,l.product_id,l.qty,l.paid line_paid,p.name product,p.category1,p.category2,
          COALESCE((SELECT SUM(r.amount) FROM refunds r WHERE r.line_id=l.id AND r.status='success' AND (r.available_day<? OR (r.available_day=? AND r.available_minute<=?))),0) refund
          FROM orders o JOIN lines l ON l.order_id=o.id JOIN products p ON p.id=l.product_id
          WHERE o.shop='tea_001' AND o.scenario=? AND o.day=? AND o.minute>=? AND o.minute<? AND o.status='confirmed'
          AND (o.day<? OR o.available_minute<=?) ORDER BY o.id,l.id''',(TODAY,TODAY,minute,sc,day,start,cutoff,TODAY,minute)).fetchall()
        result += [dict(r) for r in rows]
    totals={}
    for r in result:r['net']=r['line_paid']-r['refund'];totals[r['id']]=totals.get(r['id'],0)+r['net']
    for r in result:
        n=totals[r['id']];r['amount_band']='低于¥20' if n<2000 else '¥20–39.99' if n<4000 else '¥40–79.99' if n<8000 else '¥80及以上';r['hour']=str(r['minute']//60)+':00'
    return result

def query_sales(c,scenario,period='hour',filters=None,minute=None,*, frozen=None, include_group_counts=False):
    minute=minute or int(setting(c,'minute')); f=scope(period,minute); filters=filters or {}
    if set(filters)-set(DIMENSIONS):raise ValueError('不支持的筛选维度')
    def take(rows):return [r for r in rows if all(not v or v=='全部' or r[k]==v for k,v in filters.items())]
    # 水位受限时仍返回已知金额，但禁止计算正常经营归因。
    asof=min(minute,825) if scenario=='stale' and TODAY in f['current'] else minute
    current_rows, all_samples = frozen if frozen is not None else (
        ledger(c,scenario,f['current'],f['start'],f['end'],asof,period),
        [ledger(c,scenario,ds,f['start'],f['end'],minute,period) for ds in f['samples']])
    current=take(current_rows)
    samples=[take(rs) for rs in all_samples]
    valid=[i for i,rs in enumerate(all_samples) if rs]
    # 共享样本日：按全店金额选择中位代表日，所有维度使用同一日/周期，整数分完全可加总。
    ranked=sorted(valid,key=lambda i:sum(r['net'] for r in all_samples[i]));chosen=ranked[len(ranked)//2] if ranked else None
    base=samples[chosen] if chosen is not None else []
    actual=sum(r['net'] for r in current);baseline=sum(r['net'] for r in base);delta=actual-baseline
    quality='delayed' if asof<minute else 'baseline_missing' if chosen is None else 'ok'
    def group(key):
        agg={}
        order_ids={}
        for rows,side in [(current,'actual'),(base,'baseline')]:
            for r in rows:
                a=agg.setdefault(r[key],{'name':r[key],'actual':0,'baseline':0});a[side]+=r['net']
                if include_group_counts and side=='actual':
                    order_ids.setdefault(r[key],set()).add(r['id'])
                    a['units']=a.get('units',0)+r['qty']
                    if r['category1'] in DRINK_CATEGORIES:
                        a['drink_units'] = a.get('drink_units', 0) + r['qty']
        if include_group_counts:
            for name,a in agg.items():
                a['orders']=len(order_ids.get(name,()))
                a.setdefault('units',0)
                a.setdefault('drink_units', 0)
        for r in agg.values():r['delta']=r['actual']-r['baseline'];r['score']=r['delta']/delta if abs(delta)>=100 and quality=='ok' else None
        return sorted(agg.values(),key=lambda r:-(r['score'] or 0))
    n=len({r['id'] for r in current});bn=len({r['id'] for r in base});aov=actual/n if n else 0;baov=baseline/bn if bn else 0
    decomposition={'order_effect':(n-bn)*(aov+baov)/2,'aov_effect':(aov-baov)*(n+bn)/2} if n and bn else None
    return {'tool':'query_sales','metric':'store_net_sales_v1','snapshot_id':f'{scenario}:{period}:{minute}','scenario':scenario,'period':period,'filters':filters,'scope':f,'quality':quality,'watermark':asof,'baseline_dates':f['samples'][chosen] if chosen is not None else [],'baseline_samples':[{'dates':f['samples'][i],'revenue':sum(r['net'] for r in rs)} for i,rs in enumerate(samples)],'baseline_method':'前一等长周期，末日同比时点' if period in ('week','month') else '同星期样本的中位代表日（各维度共享）','actual':actual,'baseline':baseline,'delta':delta,'pct':delta/baseline if baseline else None,'orders':n,'baseline_orders':bn,'units':sum(r['qty'] for r in current),'baseline_units':sum(r['qty'] for r in base),'gross_paid':sum(r['line_paid'] for r in current),'baseline_gross_paid':sum(r['line_paid'] for r in base),'aov':aov,'baseline_aov':baov,'refund':sum(r['refund'] for r in current),'baseline_refund':sum(r['refund'] for r in base),'dimensions':{k:group(k) for k in DIMENSIONS},'decomposition':decomposition,'source':'SQLite unified order lines + successful refunds','sample_ids':[r['line_id'] for r in current[:8]]}

def sales_condition(sales):
    """Classify the same observed sales change for board and scanner."""
    if sales.get('error'):
        return 'unavailable','交易工具暂时不可用'
    if sales['quality']!='ok':
        title='可比数据不足' if sales['quality']=='baseline_missing' else '数据待同步'
        return 'unavailable',title
    if sales['pct'] is None or abs(sales['pct'])<.2 or abs(sales['delta'])<10000:
        return 'stable','平稳'
    return ('low' if sales['delta']<0 else 'high',
            f"近一小时销售额{'偏低' if sales['delta']<0 else '偏高'} {abs(sales['pct'])*100:.1f}%")


def get_events(c,scenario,period,external=False,minute=None):
    minute=minute or int(setting(c,'minute'));f=scope(period,minute);ext=EXTERNAL_TYPES
    rows=[]
    for r in c.execute('SELECT * FROM signals WHERE scenario=? AND day>=? AND day<=? AND (available_day<? OR (available_day=? AND available_minute<=?))',(scenario,min(f['current']),max(f['current']),TODAY,TODAY,minute)):
        r=dict(r)
        if (r['type'] in ext)!=external:continue
        r['payload']=json.loads(r['payload']);end=f['end'] if r['day']==f['current'][-1] else 1320;r['aligned']=r['start_minute']<end and r['end_minute']>f['start'];rows.append(r)
    if not external:
        for r in c.execute("SELECT * FROM onsite WHERE scenario=? AND day>=? AND day<=? AND status!='retracted' AND available_minute<=?",(scenario,min(f['current']),max(f['current']),minute)):
            r=dict(r);end=f['end'] if r['day']==f['current'][-1] else 1320;r['aligned']=r['start_minute']<end and r['end_minute']>f['start'];r['source']='店主确认';r['payload']={'fact':r['note']};rows.append(r)
    return {'tool':'get_category_signals' if external else 'get_store_events','rows':rows,'missing':['竞品实际成交不可见','同行样本不能代表全市场'] if external else ['无记录不代表现场正常','账面库存不能证明实际可售']}

def ad_performance(c,scenario,minute=None,period='today',plan=None,creative=None):
    minute=minute or int(setting(c,'minute'));f=scope(period,minute);end=f['end']//60;start=(f['start']+59)//60
    rows=[]
    # 独立使用前一个同星期/等长周期；只取两边均完整的小时，明确不与门店贡献混算。
    for side,days in [('actual',f['current']),('baseline',f['samples'][0])]:
        for i,day in enumerate(days):
            stop=end if i==len(days)-1 else 22
            for r in c.execute('SELECT * FROM ads WHERE scenario=? AND day=? AND hour>=? AND hour<?',(scenario if day==TODAY else 'base',day,start,stop)):
                if (plan is None or r['plan']==plan) and (creative is None or r['creative']==creative):
                    rows.append({**dict(r),'side':side})
    groups={}
    for key in ['plan','creative']:
        g={}
        for r in rows:
            x=g.setdefault(r[key],{'name':r[key],'actual':0,'baseline':0,'spend':0,'baseline_spend':0,'impressions':0,'clicks':0,'conversions':0});side=r['side'];x[side]+=r['attributed_sales'];x['spend' if side=='actual' else 'baseline_spend']+=r['spend']
            if side=='actual':
                for metric in ('impressions','clicks','conversions'):x[metric]+=r[metric]
        delta=sum(x['actual']-x['baseline'] for x in g.values())
        for x in g.values():
            x['delta']=x['actual']-x['baseline'];x['score']=x['delta']/delta if abs(delta)>=100 else None;x['roas']=x['actual']/x['spend'] if x['spend'] else None
            x['ctr']=x['clicks']/x['impressions'] if x['impressions'] else None;x['cvr']=x['conversions']/x['clicks'] if x['clicks'] else None;x['cpc']=x['spend']/x['clicks'] if x['clicks'] else None
        groups[key]=sorted(g.values(),key=lambda x:-(x['score'] or 0))
    return {'tool':'get_ad_performance','groups':groups,'cutoff':end*60,'period':period,'scope':f,'metric':'platform_attributed_voucher_sales','mapped_to_store':False,'source':'模拟广告报表','note':'完整小时、前一同星期/等长周期对比；点击后7天归因售券额，不能直接作为门店收入或因果增量'}

def funnel(c,scenario,period,minute=None):
    f=scope(period,minute or int(setting(c,'minute')));start=(f['start']+59)//60;end=f['end']//60
    if period in ('week','month','yesterday'):return {'tool':'get_funnel','status':'unmatched','rows':[],'note':'该周期的访问去重口径未核准，仅使用交易分解，不拼接当日访问解释历史销售'}
    if start>=end:return {'tool':'get_funnel','status':'unmatched','rows':[],'note':'半小时窗口与小时访问报表无法对齐，不做访问×转化分解'}
    # 只展示有访问埋点渠道；支付转化基于同一份渠道订单。
    rows=[dict(r) for r in c.execute('SELECT channel,SUM(visits) visits,SUM(paid_orders) orders FROM traffic WHERE scenario=? AND day=? AND hour>=? AND hour<? AND coverage=1 GROUP BY channel',(scenario,TODAY,start,end))]
    return {'tool':'get_funnel','status':'partial','rows':rows,'window':[start*60,end*60],'note':'店内客流未知；此处仅核验当期线上漏斗，跨期流量归因需同口径历史访问'}

def memories(c,scenario,symptom,category='全部',exclude_source=None):
    from .shop_memory import recall_experiences
    filters={'category1':category} if category!='全部' else {}
    rows=recall_experiences(c,scenario,symptom=symptom,filters=filters,exclude_case=exclude_source,limit=8)
    return {'tool':'find_similar_cases','rows':rows,'note':'历史经验用来排序取证路径'}

class ToolRunner:
    def __init__(self,c,scenario,minute,case=None):
        self.c=c;self.scenario=scenario;self.minute=minute;self.trace=[]
        self.analysis=None
        if case is not None:
            from .analysis_tools import AnalysisTools
            self.analysis=AnalysisTools(self,case)
    def call(self,tool_name,**args):
        name=tool_name
        if name not in TOOL_CATALOG:raise ValueError('工具未注册')
        missing=set(TOOL_CATALOG[name]['required'])-set(args)
        if missing:raise ValueError('工具参数缺失: '+','.join(missing))
        start=time.perf_counter()
        started_ns=time.time_ns()
        ref=f'tool:{len(self.trace)+1}'
        try:
            if name=='query_sales':
                if self.analysis:
                    if args['period']!=self.analysis.period:raise ValueError('诊断周期已固定')
                    out=self.analysis.query_scope(args.get('filters',{}))
                else:
                    out=query_sales(self.c,self.scenario,minute=self.minute,**args)
            elif name in ('get_store_events','get_category_signals'):
                options=dict(args);node=options.pop('node',None);kinds=options.pop('kinds',None)
                out=get_events(self.c,self.scenario,minute=self.minute,external=name=='get_category_signals',**options)
                if self.analysis and (node is not None or kinds):
                    out['rows']=self.analysis.scoped_events(out['rows'],node or {},kinds)
            elif name in TOPICS or name=='scan_external_signals':
                if self.analysis and args['period']!=self.analysis.period:
                    raise ValueError('诊断周期已固定')
                if name=='scan_external_signals':
                    out={'status':'ok','topics':read_topics(self.c,self.scenario,self.minute,**args)}
                else:
                    out=read_topic(self.c,self.scenario,self.minute,args['period'],name)
            elif name=='get_ad_performance':
                options=dict(args);node=options.pop('node',None)
                out=ad_performance(self.c,self.scenario,self.minute,**options)
                if node is not None and self.analysis:
                    out['store_links']=self.analysis.ad_links(node,options.get('plan'),options.get('creative'))
                    out['mapped_to_store']=out['store_links']['linked_orders']>0
            elif name=='get_funnel':
                if 'node' in args and self.analysis:
                    out=self.analysis.matched_funnel(args['node'])
                else:
                    out=funnel(self.c,self.scenario,minute=self.minute,**args)
            elif name=='find_similar_cases':out=memories(self.c,self.scenario,**args)
            elif name=='search_business_knowledge':
                from .knowledge_base import search
                from .shop_memory import STORE_ID
                out=search(store_id=STORE_ID if self.scenario in SCENARIOS else None,**args)
            elif name=='get_footfall_forecast':
                from .footfall import forecast
                out=forecast(self.c,self.scenario,self.minute)
            elif name=='get_external_evidence':
                from .external_feed import case_evidence,find_item,find_public_item
                from .wind_preferences import followed
                from .wind_daily import discovered
                item = case_evidence(self.c,self.analysis.case['id'],args['source_id']) if self.analysis else None
                if not item:
                    source_id=args['source_id']
                    if isinstance(source_id,str) and source_id.startswith('public:'):
                        item=find_public_item(source_id) if not self.analysis else None
                    elif isinstance(source_id,str) and source_id.startswith('followed:'):
                        item=followed(self.c,source_id) if not self.analysis else None
                    elif isinstance(source_id,str) and source_id.startswith('news:'):
                        item=discovered(self.c,source_id) if not self.analysis else None
                    else:
                        item=find_item(self.c,self.scenario,self.minute,source_id)
                    if not item and not self.analysis:
                        saved=self.c.execute('SELECT payload FROM wind_favorites WHERE id=?',(source_id,)).fetchone()
                        item=json.loads(saved[0]) if saved else None
                out={'status':'ok','item':item,'source_refs':[item['id']]} if item else {'status':'no_data'}
            elif name=='load_skill':
                from .skills import load_skill
                out=load_skill(**args)
            elif name in WIND_TOOLS:
                from .wind_planning import RUNNERS
                out=RUNNERS[name](self,**args)
            else:
                if self.analysis is None:raise ValueError('此工具需要已绑定的诊断任务')
                out=getattr(self.analysis,name)(**args)
            trace_args={k:v for k,v in args.items() if k!='frozen'}
            if args.get('frozen') is not None:trace_args['uses_frozen_ledger']=True
            context={'scenario':self.scenario,'as_of_minute':self.minute}
            if self.analysis is not None:
                context.update({'case_id':self.analysis.case['id'],'period':self.analysis.period,
                                'filters':self.analysis.filters,'snapshot_id':self.analysis.snapshot_id})
            self.trace.append({'tool':name,'arguments':trace_args,'bound_context':context,'status':'ok','elapsed_ms':round((time.perf_counter()-start)*1000,2),'result':out,
                               'evidence_ref':ref,'timing_ns':[started_ns,time.time_ns()]});return out
        except Exception as e:
            out={'tool':name,'error':type(e).__name__,'message':str(e)}
            context={'scenario':self.scenario,'as_of_minute':self.minute}
            if self.analysis is not None:
                context.update({'case_id':self.analysis.case['id'],'period':self.analysis.period,
                                'filters':self.analysis.filters,'snapshot_id':self.analysis.snapshot_id})
            self.trace.append({'tool':name,'arguments':{k:v for k,v in args.items() if k!='frozen'},
                               'bound_context':context,'status':'failed','result':out,
                               'evidence_ref':ref,'timing_ns':[started_ns,time.time_ns()]})
            return out
