"""Read tools for the closing workflow. Every returned value is snapshotted in daily_evidence."""
import json, statistics, time
from datetime import date,timedelta
from urllib.parse import urlencode
from .db import TODAY,dump
from .tools import query_sales,ledger,get_events,ad_performance,DIMENSIONS

CATALOG={
    'daily_sales':'统一净销售额、完整性、共享比较基线',
    'daily_contributors':'绝对金额贡献排序及抵消项；跨维度不可加总',
    'daily_internal':'当天经营与店主事实、独立广告报表',
    'tomorrow_operations':'截至报告时已知的营业、排班、补货、活动和履约预订',
    'tomorrow_external':'已发布天气、日历、商圈与竞品快照及来源状态',
    'revenue_forecast':'历史同星期中位数与滚动回测经验误差；不使用LLM计算金额'
}


class DailyTools:
    def __init__(self,c,context):self.c=c;self.context=context;self.trace=[];self.evidence=[]
    def call(self,name,**args):
        if name not in CATALOG:raise ValueError('未知晚报工具')
        start=time.perf_counter();began=time.time_ns();rid=self.context['report_id'];eid=f'{rid}:{name}'
        result=getattr(self,'_'+name)(**args)
        self.c.execute('INSERT INTO daily_evidence VALUES(?,?,?,?,?)',(eid,rid,name,CATALOG[name],dump(result)))
        link='/daily-data.html?'+urlencode({'report_id':rid,'evidence_id':eid})
        self.evidence.append({'id':eid,'kind':name,'label':CATALOG[name],'url':link})
        context={key:self.context.get(key) for key in ('report_id','scenario','business_date','period','minute')}
        self.trace.append({'tool':name,'arguments':args,'bound_context':context,'status':'ok','elapsed_ms':round((time.perf_counter()-start)*1000,2),
                           'timing_ns':[began,time.time_ns()],
                           'evidence_id':eid,'result':result})
        return result
    def _daily_sales(self):
        x=self.context;c=self.c;sc=x['scenario'];minute=x['minute']
        s=query_sales(c,sc,x['period'],minute=minute)
        watermarks=[dict(r) for r in c.execute('SELECT * FROM source_watermarks WHERE scenario=? AND day=? AND available_minute<=?',
                    (sc if x['business_date']==TODAY else 'base',x['business_date'],minute))]
        close=x['profile']['closes'];is_closed=x['business_date']<TODAY or minute>=close+5
        complete=bool(watermarks) and all(r['quality']=='ok' and r['complete_through']>=close and r['coverage']==1 for r in watermarks)
        quality='ok' if s['quality']=='ok' and complete and is_closed else 'partial' if s['quality']=='ok' else s['quality']
        return {'sales':s,'source_watermarks':watermarks,'quality':quality,'is_closed':is_closed,
                'status_note':'打烊暂报；未完整同步或尚未打烊' if quality!='ok' else '截至本次快照，全天交易与退款来源已同步',
                'refund_policy':'截至观察时点已知成功退款；后续退款到账可修订历史，不代表最终结算',
                'simulated':True}
    def _daily_contributors(self,sales):
        if sales['quality']!='ok':return {'groups':[],'top':[],'reason':'交易或基线水位不足，暂停贡献判断'}
        groups=[];top=[]
        for dimension,rows in sales['dimensions'].items():
            ordered=sorted(rows,key=lambda r:abs(r['delta']),reverse=True)
            selected=[r for r in ordered if abs(r['delta'])>=8000 and (r['score'] is None or abs(r['score'])>=.2)]
            groups.append({'key':dimension,'label':DIMENSIONS[dimension],'rows':ordered,'important_rows':selected})
            if selected and dimension in ('category1','product','channel','customer','amount_band','hour'):
                top.append({'dimension':dimension,'label':DIMENSIONS[dimension],**selected[0]})
        top.sort(key=lambda r:abs(r['delta']),reverse=True)
        return {'groups':groups,'top':top[:6],'denominator_delta_fen':sales['delta'],
                'warning':'不同维度覆盖同一笔收入，贡献不得跨维度累加；变化金额不是因果影响'}
    def _daily_internal(self):
        x=self.context
        return {'events':get_events(self.c,x['scenario'],x['period'],minute=x['minute']),
                'external_events':get_events(self.c,x['scenario'],x['period'],external=True,minute=x['minute']),
                'ads':ad_performance(self.c,x['scenario'],x['minute'],x['period']),
                'source_note':'广告完整小时、平台归因售券额；无核销映射时不计入门店净额解释',
                'unknowns':['现场实物库存未数字化盘点','无记录不能证明现场正常']}
    def _tomorrow_operations(self):
        x=self.context;sc=x['scenario'];target=x['target_date'];cut=x['as_of']
        out={}
        for table in ('planned_operations','campaign_schedule','supply_commitments','preorder_commitments'):
            field='fulfill_day' if table=='preorder_commitments' else 'target_day'
            rows=[]
            for raw in self.c.execute(f'SELECT * FROM {table} WHERE scenario=? AND {field}=? AND known_at<=?',(sc,target,cut)):
                row=dict(raw);row['payload']=json.loads(row['payload']);rows.append(row)
            out[table]=rows
        out['preorders_add_to_forecast']=False
        out['note']='预订只用于履约和备料提醒；已提前支付金额不重复加进目标日销售额预测；未确认补货不作为已到货'
        return out
    def _tomorrow_external(self):
        x=self.context;rows=[]
        for raw in self.c.execute('SELECT * FROM external_snapshots WHERE scenario=? AND target_day=? AND published_at<=? AND fetched_at<=? ORDER BY kind,published_at DESC',
                                   (x['scenario'],x['target_date'],x['as_of'],x['as_of'])):
            row=dict(raw);row['payload']=json.loads(row['payload']);row['source_url']=None;rows.append(row)
        # A provider may have several revisions; preserve only the newest per kind/scope/window.
        latest={}
        for r in rows:latest.setdefault((r['kind'],r['region'],r['starts'],r['ends']),r)
        events=list(latest.values())
        return {'events':events,'sources':[{'kind':kind,'status':'available' if any(r['kind']==kind for r in events) else 'missing',
                    'mode':'simulated_snapshot'} for kind in ('weather','calendar','district','competitor')],
                'missing_is_not_absence':True,'note':'来源全部模拟；只使用当晚已发布版本，不联网伪装抓取，不把天气预报当实际天气'}
    def _revenue_forecast(self,quality,operations):
        x=self.context;target=date.fromisoformat(x['target_date']);days=[]
        for row in self.c.execute("SELECT DISTINCT day FROM orders WHERE shop='tea_001' AND scenario='base' AND day<? ORDER BY day",(x['business_date'],)):
            ds=row[0];rs=ledger(self.c,'base',[ds],480,1320,x['minute'],'yesterday')
            if rs:days.append({'day':ds,'weekday':date.fromisoformat(ds).weekday(),'net_fen':sum(r['net'] for r in rs)})
        peers=[r for r in days if r['weekday']==target.weekday()][-8:]
        error=[]
        for i,item in enumerate(days):
            previous=[r['net_fen'] for r in days[:i] if r['weekday']==item['weekday']][-8:]
            if len(previous)>=3:error.append(abs(item['net_fen']-statistics.median(previous)))
        result={'method_version':'same_weekday_median_v1','target_date':x['target_date'],'metric_id':'store_net_sales_v1',
                'training_days':peers,'feature_as_of':x['as_of'],'adjustments':[],
                'backtest':{'method':'walk_forward_prior_days_only','samples':len(error),
                            'mae_fen':round(statistics.mean(error)) if error else None},
                'limitations':['历史合成数据仅验证工作流，不证明真实预测准确性','天气/活动未拟合系数，不增减数值预测',
                               '预订不加总；原料用量不是实物余量','区间为历史经验范围，不承诺概率覆盖率'],
                'basis':'最近至多8个同星期完整营业日中位数；滚动回测绝对误差80%分位；最小范围为基线±10%'}
        if quality!='ok' or len(peers)<3:
            return {**result,'status':'unavailable','point_fen':None,'low_fen':None,'high_fen':None,
                    'text':'今日来源未齐或历史可比日不足，暂不发布明日数值预测。'}
        point=round(statistics.median(r['net_fen'] for r in peers))
        hours=[p for p in operations['planned_operations'] if p['kind']=='hours' and p['status']=='confirmed']
        if hours:
            duration=sum(max(0,p['ends']-p['starts']) for p in hours)
            if duration!=840:
                result['limitations'].append('明日营业时长变化，暂无小时销售形态校正；保留历史全天参考')
                return {**result,'status':'baseline_only','point_fen':point,'low_fen':None,'high_fen':None,
                        'text':f'历史同星期全天参考¥{point/100:,.0f}；明日营业时段变化，暂不给经营预测区间。'}
        sorted_errors=sorted(error);q=sorted_errors[min(len(sorted_errors)-1,int(.8*len(sorted_errors)))] if error else 0
        width=max(round(point*.1),round(q));low=max(0,point-width);high=point+width
        return {**result,'status':'baseline_with_range','point_fen':point,'low_fen':low,'high_fen':high,
                'text':f'明日同口径销售额基线¥{point/100:,.0f}，历史经验范围¥{low/100:,.0f}—¥{high/100:,.0f}；天气与活动尚未计入数值调整。'}
