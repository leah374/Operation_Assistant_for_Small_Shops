import json, time
from datetime import date,timedelta
from .db import TODAY,SCENARIOS,setting

DIMENSIONS={'category1':'一级品类','category2':'二级品类','product':'商品','channel':'渠道','fulfillment':'履约方式','customer':'新老客','amount_band':'订单金额段','discount_class':'优惠方式','business':'业务场景','hour':'小时'}
PERIODS={'hour':'近一小时','today':'今日截至回放时点','yesterday':'昨日全天','week':'近7天同期','month':'近28天同期'}
TOOL_CATALOG={
 'query_sales':{'description':'查询统一交易、可比基线与金额贡献','required':['period'],'properties':{'period':list(PERIODS),'filters':list(DIMENSIONS)}},
 'get_store_events':{'description':'获取营业、供给、活动、价格、服务及人工事实','required':['period']},
 'get_category_signals':{'description':'获取有时间地域边界的天气、日历、竞品、商圈、同行信号','required':['period']},
 'get_ad_performance':{'description':'按计划及素材聚合广告花费与平台归因售券额；不并入门店额','required':[],'properties':{'period':list(PERIODS)}},
 'get_funnel':{'description':'只返回同渠道同窗口的访问与订单口径核验','required':['period']},
 'find_similar_cases':{'description':'按门店场景、症状、品类和有效期检索经验；不可代替当期证据','required':['symptom']},
 'load_skill':{'description':'加载排查方法和反证规则','required':['name']}}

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

def query_sales(c,scenario,period='hour',filters=None,minute=None):
    minute=minute or int(setting(c,'minute')); f=scope(period,minute); filters=filters or {}
    if set(filters)-set(DIMENSIONS):raise ValueError('不支持的筛选维度')
    def take(rows):return [r for r in rows if all(not v or v=='全部' or r[k]==v for k,v in filters.items())]
    # 水位受限时仍返回已知金额，但禁止计算正常经营归因。
    asof=min(minute,825) if scenario=='stale' and TODAY in f['current'] else minute
    current=take(ledger(c,scenario,f['current'],f['start'],f['end'],asof,period))
    all_samples=[ledger(c,scenario,ds,f['start'],f['end'],minute,period) for ds in f['samples']]
    samples=[take(rs) for rs in all_samples]
    valid=[i for i,rs in enumerate(all_samples) if rs]
    # 共享样本日：按全店金额选择中位代表日，所有维度使用同一日/周期，整数分完全可加总。
    ranked=sorted(valid,key=lambda i:sum(r['net'] for r in all_samples[i]));chosen=ranked[len(ranked)//2] if ranked else None
    base=samples[chosen] if chosen is not None else []
    actual=sum(r['net'] for r in current);baseline=sum(r['net'] for r in base);delta=actual-baseline
    quality='delayed' if asof<minute else 'baseline_missing' if chosen is None else 'ok'
    def group(key):
        agg={}
        for rows,side in [(current,'actual'),(base,'baseline')]:
            for r in rows:
                a=agg.setdefault(r[key],{'name':r[key],'actual':0,'baseline':0});a[side]+=r['net']
        for r in agg.values():r['delta']=r['actual']-r['baseline'];r['score']=r['delta']/delta if abs(delta)>=100 and quality=='ok' else None
        return sorted(agg.values(),key=lambda r:-(r['score'] or 0))
    n=len({r['id'] for r in current});bn=len({r['id'] for r in base});aov=actual/n if n else 0;baov=baseline/bn if bn else 0
    decomposition={'order_effect':(n-bn)*(aov+baov)/2,'aov_effect':(aov-baov)*(n+bn)/2} if n and bn else None
    return {'tool':'query_sales','metric':'store_net_sales_v1','snapshot_id':f'{scenario}:{period}:{minute}','scenario':scenario,'period':period,'filters':filters,'scope':f,'quality':quality,'watermark':asof,'baseline_dates':f['samples'][chosen] if chosen is not None else [],'baseline_samples':[{'dates':f['samples'][i],'revenue':sum(r['net'] for r in rs)} for i,rs in enumerate(samples)],'baseline_method':'前一等长周期，末日同比时点' if period in ('week','month') else '同星期样本的中位代表日（各维度共享）','actual':actual,'baseline':baseline,'delta':delta,'pct':delta/baseline if baseline else None,'orders':n,'baseline_orders':bn,'aov':aov,'baseline_aov':baov,'refund':sum(r['refund'] for r in current),'baseline_refund':sum(r['refund'] for r in base),'dimensions':{k:group(k) for k in DIMENSIONS},'decomposition':decomposition,'source':'SQLite unified order lines + successful refunds','sample_ids':[r['line_id'] for r in current[:8]]}

def get_events(c,scenario,period,external=False,minute=None):
    minute=minute or int(setting(c,'minute'));f=scope(period,minute);ext={'weather','calendar','competitor','district','peer','season'}
    rows=[]
    for r in c.execute('SELECT * FROM signals WHERE scenario=? AND day>=? AND day<=? AND (available_day<? OR (available_day=? AND available_minute<=?))',(scenario,min(f['current']),max(f['current']),TODAY,TODAY,minute)):
        r=dict(r)
        if (r['type'] in ext)!=external:continue
        r['payload']=json.loads(r['payload']);end=f['end'] if r['day']==f['current'][-1] else 1320;r['aligned']=r['start_minute']<end and r['end_minute']>f['start'];rows.append(r)
    if not external:
        for r in c.execute("SELECT * FROM onsite WHERE scenario=? AND day>=? AND day<=? AND status!='retracted' AND available_minute<=?",(scenario,min(f['current']),max(f['current']),minute)):
            r=dict(r);end=f['end'] if r['day']==f['current'][-1] else 1320;r['aligned']=r['start_minute']<end and r['end_minute']>f['start'];r['source']='店主确认';r['payload']={'fact':r['note']};rows.append(r)
    return {'tool':'get_category_signals' if external else 'get_store_events','rows':rows,'missing':['竞品实际成交不可见','同行样本不能代表全市场'] if external else ['无记录不代表现场正常','账面库存不能证明实际可售']}

def ad_performance(c,scenario,minute=None,period='today'):
    minute=minute or int(setting(c,'minute'));f=scope(period,minute);end=f['end']//60;start=(f['start']+59)//60
    rows=[]
    # 独立使用前一个同星期/等长周期；只取两边均完整的小时，明确不与门店贡献混算。
    for side,days in [('actual',f['current']),('baseline',f['samples'][0])]:
        for i,day in enumerate(days):
            stop=end if i==len(days)-1 else 22
            for r in c.execute('SELECT * FROM ads WHERE scenario=? AND day=? AND hour>=? AND hour<?',(scenario if day==TODAY else 'base',day,start,stop)):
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
    result=[]
    for rr in c.execute("SELECT * FROM memories WHERE status NOT IN ('archived','retracted') AND valid_from<=? AND valid_until>=?",(TODAY,TODAY)):
        r=dict(rr)
        if r['source_id']==exclude_source:continue
        if symptom!='any' and r['symptom'] not in (symptom,'any'):continue
        if category!='全部' and r['category'] not in ('全部',category):continue
        r['match']='同场景' if r['scenario']==scenario else '跨场景参考';result.append(r)
    result.sort(key=lambda r:(r['scenario']==scenario,r['status']=='verified',r['version']),reverse=True)
    return {'tool':'find_similar_cases','rows':result[:8],'note':'历史经验仅决定优先查什么，不提升本期证据等级'}

class ToolRunner:
    def __init__(self,c,scenario,minute):self.c=c;self.scenario=scenario;self.minute=minute;self.trace=[]
    def call(self,tool_name,**args):
        name=tool_name
        if name not in TOOL_CATALOG:raise ValueError('工具未注册')
        missing=set(TOOL_CATALOG[name]['required'])-set(args)
        if missing:raise ValueError('工具参数缺失: '+','.join(missing))
        start=time.perf_counter()
        try:
            if name=='query_sales':out=query_sales(self.c,self.scenario,minute=self.minute,**args)
            elif name=='get_store_events':out=get_events(self.c,self.scenario,minute=self.minute,**args)
            elif name=='get_category_signals':out=get_events(self.c,self.scenario,external=True,minute=self.minute,**args)
            elif name=='get_ad_performance':out=ad_performance(self.c,self.scenario,self.minute,**args)
            elif name=='get_funnel':out=funnel(self.c,self.scenario,minute=self.minute,**args)
            elif name=='find_similar_cases':out=memories(self.c,self.scenario,**args)
            else:
                from .skills import load_skill
                out=load_skill(args['name'])
            self.trace.append({'tool':name,'arguments':args,'status':'ok','elapsed_ms':round((time.perf_counter()-start)*1000,2),'result':out});return out
        except Exception as e:
            out={'tool':name,'error':type(e).__name__,'message':str(e)};self.trace.append({'tool':name,'arguments':args,'status':'failed','result':out});return out
