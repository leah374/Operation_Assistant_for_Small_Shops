"""Scoped diagnosis tools. Bound to one case and one frozen pair of transaction windows."""
import hashlib
import json
import math
import zlib
from collections import Counter, defaultdict
from fractions import Fraction

from .analysis_metrics import FORMULAS, METRIC_FIELDS, aggregate, decompose, wire
from .db import TODAY, dump, setting

CATALOG = {
    'get_analysis_context': ('绑定诊断、冻结交易和统一比较基线', []),
    'check_data_quality': ('校验交易与基线，列出可用来源和观察水位', []),
    'get_triage_summary': ('一次读根范围的指标、三因素与各维度主要金额项', []),
    'rank_candidate_branches': ('用金额、查询意图和同期经营线索排序待调查分支', ['triage']),
    'split_metric_by_dimension': ('横向切分范围，校验可加总关系并保留抵消项', ['node', 'dimension']),
    'decompose_metric': ('按已注册的公式做可对账分解', ['node', 'formula']),
    'compare_windows': ('按时间顺序比较同范围、同基线各窗口', ['node']),
    'compare_event_windows': ('核对一个已知事件的前中后时序、固定日基线和互斥切片', ['node','event_id']),
    'compare_control_slices': ('比较两个不重叠切片，结果只作为同期参照', ['node','reference']),
    'get_price_promotion_details': ('核对同商品实收和整单优惠证据', ['node']),
    'get_launch_performance': ('评估上新后的净额、同档商品、退款、原料余额与留汰建议', ['node']),
    'get_promotion_review': ('读取优惠核销、进度目标、补贴、匹配同期和下次活动建议', ['node']),
    'get_fulfillment_experience': ('核对制作观察、反馈覆盖和成功退款原因', ['node']),
    'assess_hypothesis_evidence': ('校验窗口、对象、反证并判候选等级', ['node','events']),
    'probe_attribution_branch': ('浅查候选切片的订单、净额主因素和同范围事件', ['node']),
    'save_analysis_step': ('运行器记录已核验步骤和证据引用，由诊断版本事务落库', ['step']),
    'request_owner_clarification': ('从未闭合的经营证据生成一个待回答问题', ['candidates','events']),
    'get_customer_cohorts': ('读取客群标签、身份覆盖及可识别的重复交易', ['node']),
    'compare_after_action': ('查已执行行动的等长窗口结果', ['action_id','minutes']),
}
P1 = {'get_customer_cohorts','compare_after_action'}


class AnalysisTools:
    def __init__(self, runner, case):
        self.runner, self.connection, self.case = runner, runner.c, case
        self.period, self.minute = case['period'], case['as_of']
        self.filters = {k:v for k,v in json.loads(case['filters']).items() if v and v != '全部'}
        self.steps = []
        self.events = {}
        self.sales = None
        self.pair = None
        self.snapshot_id = None

    def get_analysis_context(self):
        from .tools import ledger, scope, query_sales
        window = scope(self.period, self.minute)
        key = dump([self.case['scenario'], self.period, self.minute])
        saved = self.connection.execute('SELECT * FROM analysis_ledger WHERE case_id=?', (self.case['id'],)).fetchone()
        if saved and saved['context_key'] == key:
            frozen = json.loads(zlib.decompress(saved['payload']))
        else:
            cutoff = min(self.minute, 825) if self.case['scenario'] == 'stale' and TODAY in window['current'] else self.minute
            frozen = [ledger(self.connection,self.case['scenario'],window['current'],window['start'],window['end'],cutoff,self.period),
                      [ledger(self.connection,self.case['scenario'],days,window['start'],window['end'],self.minute,self.period)
                       for days in window['samples']]]
            self.connection.execute("""
                INSERT INTO analysis_ledger VALUES(?,?,?) ON CONFLICT(case_id) DO UPDATE
                SET context_key=excluded.context_key,payload=excluded.payload
            """, (self.case['id'], key, zlib.compress(dump(frozen).encode())))
        self.sales = query_sales(self.connection,self.case['scenario'],self.period,
                                 json.loads(self.case['filters']),self.minute,frozen=frozen)
        dates = self.sales['baseline_dates']
        self.pair = (frozen[0], frozen[1][window['samples'].index(dates)] if dates else [])
        token = hashlib.sha256(dump(frozen).encode()).hexdigest()[:12]
        self.snapshot_id = self.sales['snapshot_id']+':'+token
        self.sales['snapshot_id'] = self.snapshot_id
        return {'case_id':self.case['id'],'period':self.period,'filters':self.filters,'snapshot_id':self.snapshot_id,
                'baseline_id':','.join(dates),'window':window,'sales':self.sales}

    def check_data_quality(self):
        return {'status':self.sales['quality'],'watermark':self.sales['watermark'],
                'baseline_days':self.sales['baseline_dates'],'eligible':self.sales['quality']=='ok',
                'source':'confirmed order lines and visible successful refunds',
                'limitations':['历史天气、库存实物、未支付取消及客服工单覆盖不完整','模拟访问由订单推算，不能提供独立客流证据']}

    def query_scope(self, filters):
        from .tools import DIMENSIONS
        if set(filters)-DIMENSIONS.keys() or any(self.filters.get(k,v)!=v for k,v in filters.items()):
            raise ValueError('筛选超出当前诊断范围')
        actual,baseline=self.rows({'filters':filters})
        a,b=aggregate(actual),aggregate(baseline)
        return {'snapshot_id':self.snapshot_id,'baseline_dates':self.sales['baseline_dates'],
                'quality':self.sales['quality'],'filters':{**self.filters,**filters},'actual':a,'baseline':b,
                'delta':a['net_fen']-b['net_fen'],'sample_ids':[r['line_id'] for r in actual[:8]]}

    def scoped_events(self, rows, node, kinds):
        current,baseline=self.rows(node)
        categories={r['category1'] for r in current+baseline}
        channels={r['channel'] for r in current+baseline}
        lo,hi=node.get('minutes',[0,1440])
        hour=node.get('filters',{}).get('hour')
        if hour is not None:
            slot=int(hour.split(':')[0])*60
            lo,hi=max(lo,slot),min(hi,slot+60)
        return [{**r,'aligned':r['aligned'] and r['start_minute']<hi and r['end_minute']>lo}
                for r in rows if (not kinds or r['type'] in kinds)
                and r['category'] in categories|{'全部'} and r['channel'] in channels|{'全部'}]

    def get_launch_performance(self, node):
        from .merchandising import launched_products
        actual,_=self.rows(node)
        return launched_products(self.connection,self.case['scenario'],self.period,self.minute,
                                 actual,{**self.filters,**node.get('filters',{})})

    def get_promotion_review(self, node):
        from .merchandising import promotion_review
        actual,_=self.rows(node)
        return promotion_review(self.connection,self.case['scenario'],self.period,self.minute,
                                actual,{**self.filters,**node.get('filters',{})},self.case['question'])

    def rows(self, node=None):
        from .tools import DIMENSIONS
        node = node or {}
        filters = node.get('filters', {})
        if set(filters)-DIMENSIONS.keys() or any(self.filters.get(k, v) != v for k,v in filters.items()):
            raise ValueError('子范围必须继承诊断过滤条件')
        begin, end = node.get('minutes', [0,1440])
        if not 0 <= begin < end <= 1440:
            raise ValueError('无效时间窗口')
        scoped = {**self.filters, **filters}
        return tuple([r for r in rows if begin <= r['minute'] < end
                      and all(r[k] == v for k,v in scoped.items())] for rows in self.pair)

    def get_triage_summary(self):
        actual, baseline = self.rows()
        formula = decompose('net-sales-three-factor-v1', actual, baseline)
        dimensions = {}
        for name, rows in self.sales['dimensions'].items():
            dimensions[name] = sorted(rows,key=lambda r:(-abs(r['delta']),r['name']))[:3]
        return {'snapshot_id':self.snapshot_id,'actual':aggregate(actual),'baseline':aggregate(baseline),
                'dimensions':dimensions,'formula':formula}

    def probe_attribution_branch(self, node):
        actual,baseline=self.rows(node)
        current,reference=aggregate(actual),aggregate(baseline)
        formula=decompose('net-sales-three-factor-v1',actual,baseline)
        events=self.scoped_events(self.events.values(),node,None)
        return {'status':'ok','snapshot_id':self.snapshot_id,'filters':{**self.filters,**node['filters']},
                'delta_fen':current['net_fen']-reference['net_fen'],
                'current':current,'baseline':reference,'formula':formula,
                'aligned_events':[{'id':row['id'],'type':row['type'],'status':row['status']}
                                  for row in events if row['aligned'] and row.get('region_match') is not False]}

    def rank_candidate_branches(self, triage, events=()):
        choices = []
        direction = triage['formula']['delta']
        for dimension in ('category1','channel','hour','product','customer','discount_class','amount_band','category2','fulfillment','business'):
            if dimension in self.filters:
                continue
            for row in triage['dimensions'].get(dimension, ())[:2]:
                if abs(row['delta']) < 2500:
                    continue
                matches = [e['id'] for e in events if e['aligned'] and
                           (dimension == 'channel' and e.get('channel') == row['name'] or
                            dimension == 'category1' and e.get('category') == row['name'])]
                directional = 1 if row['delta']*direction >= 0 or abs(direction)<100 else .65
                strength = abs(row['delta'])*directional*(1.2 if matches else 1)
                if dimension in ('category1','channel','product') or row['name'] in self.case['question']:
                    strength *= 1.15
                choices.append({'id':f'{dimension}:{row["name"]}','dimension':dimension,'name':row['name'],
                                'delta_fen':row['delta'],'filters':{dimension:row['name']},
                                'root_share':row['score'],'event_ids':matches,'priority':round(strength),
                                'direction':'offset' if directional < 1 else 'same_direction'})
        return sorted(choices,key=lambda r:(-r['priority'],r['id']))

    def split_metric_by_dimension(self, node, dimension, metric='net_fen'):
        from .tools import DIMENSIONS
        if dimension not in DIMENSIONS or dimension in (self.filters | node.get('filters',{})):
            raise ValueError('不能对已固定或未知维度继续切分')
        if metric not in METRIC_FIELDS | {'paid_orders_effect'}:
            raise ValueError('指标不能横向切分')
        current, baseline = self.rows(node)
        totals = aggregate(current),aggregate(baseline)
        additive = True
        field = 'paid_orders' if metric == 'paid_orders_effect' else metric
        current_groups, baseline_groups = defaultdict(list), defaultdict(list)
        for row in current:current_groups[row[dimension]].append(row)
        for row in baseline:baseline_groups[row[dimension]].append(row)
        if field in ('paid_orders','refund_orders'):
            for rows in (current,baseline):
                membership = defaultdict(set)
                for row in rows:
                    if field != 'refund_orders' or row['refund'] > 0:
                        membership[row['id']].add(row[dimension])
                additive &= all(len(values)==1 for values in membership.values())
        multiplier = Fraction(1)
        if metric == 'paid_orders_effect':
            rates = [Fraction(t['paid_fen'],t['paid_orders']) for t in totals if t['paid_orders']]
            multiplier = sum(rates)/len(rates) if rates else Fraction(0)
        rows = []
        parent_delta = (totals[0][field]-totals[1][field])*multiplier
        child_total = Fraction(0)
        for name in sorted(current_groups.keys() | baseline_groups.keys()):
            a,b = aggregate(current_groups[name])[field],aggregate(baseline_groups[name])[field]
            impact = (a-b)*multiplier
            child_total += impact
            rows.append({'name':name,'filters':{**node.get('filters',{}),dimension:name},
                         'current':a,'baseline':b,'delta':wire(impact),
                         'share':float(impact/parent_delta) if additive and abs(parent_delta)>=(100 if metric.endswith('fen') or metric=='paid_orders_effect' else 1) else None})
        return {'status':'ok','snapshot_id':self.snapshot_id,'dimension':dimension,'metric':metric,'counts_field':field,
                'delta_unit':'fen' if metric.endswith('fen') or metric=='paid_orders_effect' else 'count',
                'parent_delta':wire(parent_delta),'edge':'additive' if additive else 'association',
                'reconciliation_error':wire(parent_delta-child_total) if additive else None,
                'shared_ticket_fen':wire(multiplier) if metric=='paid_orders_effect' else None,
                'rows':sorted(rows,key=lambda r:(-abs(r['delta']),r['name']))}

    def decompose_metric(self, node, formula):
        if formula not in FORMULAS:
            raise ValueError('未知公式')
        current,baseline=self.rows(node)
        funnel = self.matched_funnel(node) if formula=='online-orders-funnel-v1' else None
        return {**decompose(formula,current,baseline,funnel=funnel),'snapshot_id':self.snapshot_id}

    def compare_windows(self, node, windows=None):
        current,baseline=self.rows(node)
        if windows is not None:
            if not isinstance(windows,list) or not 1<=len(windows)<=6 or any(
                    not isinstance(w,list) or len(w)!=2 or not all(type(t) is int for t in w)
                    or not 0<=w[0]<w[1]<=1440 for w in windows):
                raise ValueError('窗口须由1至6个合法的起止分钟组成')
            result=[]
            for start,end in windows:
                a,b=(aggregate(r for r in side if start<=r['minute']<end) for side in (current,baseline))
                result.append({'start':start,'end':end,'current':a,'baseline':b,'delta_fen':a['net_fen']-b['net_fen']})
            return {'status':'ok','windows':result,'unit':'fen','snapshot_id':self.snapshot_id,
                    'note':'各窗口描述自同一个锁定交易范围；留意重叠或部分营业窗口'}
        time_groups=defaultdict(lambda: [0,0])
        for side, rows in enumerate((current,baseline)):
            for row in rows:time_groups[row['minute']//60][side]+=row['net']
        windows=[{'start':h*60,'end':(h+1)*60,'actual_fen':v[0],'baseline_fen':v[1],'delta_fen':v[0]-v[1]}
                 for h,v in sorted(time_groups.items())]
        first=next((r['start'] for r in windows if abs(r['delta_fen'])>=2500),None)
        return {'status':'ok','windows':windows,'first_material_bucket':first,'unit':'fen',
                'note':'首个达到金额阈值的小时桶；覆盖边缘可能不足一小时，不能精确推断异动起点'}

    def compare_event_windows(self, node, event_id):
        event=self.events.get(event_id)
        if event is None:
            raise ValueError('只能核验当前任务已取到的经营事件')
        period_days=self.sales['scope']['current']
        baseline_days=self.sales['baseline_dates']
        if event['day'] not in period_days or not event['aligned']:
            return {'status':'not_applicable','event_id':event_id,'judgment':'outside_window'}
        index=period_days.index(event['day'])
        if index>=len(baseline_days):
            return {'status':'missing','event_id':event_id,'judgment':'insufficient'}
        window=self.sales['scope']
        lo,hi=node.get('minutes',[0,1440])
        lo=max(lo,window['start'])
        hi=min(hi,window['end'] if index==len(period_days)-1 else 1320)
        filters={**self.filters,**node.get('filters',{})}
        if 'hour' in filters:
            hour=int(filters['hour'].split(':')[0])*60
            lo,hi=max(lo,hour),min(hi,hour+60)
        start,end=max(lo,event['start_minute']),min(hi,event['end_minute'])
        if start>=end:
            return {'status':'not_applicable','event_id':event_id,'judgment':'outside_window'}

        actual,baseline=self.rows(node)
        pair=([r for r in actual if r['day']==event['day']],
              [r for r in baseline if r['day']==baseline_days[index]])
        target={field:event[key] for key,field in [('category','category1'),('channel','channel')]
                if event.get(key) not in (None,'全部')}

        def matches(row):
            return all(row[field]==value for field,value in target.items())

        def window_stats(left,right,predicate):
            if left>=right:
                return None
            a,b=(aggregate(r for r in side if left<=r['minute']<right and predicate(r))
                 for side in pair)
            return {'window':[left,right],'current':a,'baseline':b,'delta_fen':a['net_fen']-b['net_fen'],
                    'delta_orders':a['paid_orders']-b['paid_orders']}

        active=window_stats(start,end,matches)
        controls=[]
        if target:
            reference=window_stats(start,end,lambda r:not matches(r))
            if reference['current']['paid_orders'] or reference['baseline']['paid_orders']:
                controls.append({'slice':'同范围未覆盖商品或渠道',**reference})
        else:
            for channel in sorted({r['channel'] for side in pair for r in side}):
                reference=window_stats(start,end,lambda r:r['channel']==channel)
                if reference['current']['paid_orders'] or reference['baseline']['paid_orders']:
                    controls.append({'slice':channel,**reference})
        direction={'supply':-1,'stock_warning':-1,'weather':-1,'channel_pause':-1,
                   'service':-1,'promotion':1}.get(event['type'])
        expected=active['delta_fen']*direction if direction else None
        if event.get('region_match') is False:
            judgment='insufficient'
        elif expected is None:
            judgment='context'
        elif expected>=100:
            judgment='consistent'
        elif expected<=-100:
            judgment='conflicting'
        else:
            judgment='insufficient'

        return {'status':'ok','event_id':event_id,'snapshot_id':self.snapshot_id,
                'day':event['day'],'baseline_day':baseline_days[index],'target':target,'judgment':judgment,
                'before':window_stats(max(lo,start-60),start,matches),'active':active,
                'after':window_stats(end,min(end+60,hi),matches),'controls':controls,
                'note':'前后窗口按各自固定日对照；参照切片用于描述差异，未估计事件的因果金额。'}
    def compare_control_slices(self, node, reference):
        left,right=self.rows(node),self.rows(reference)
        overlap=any(set(r['line_id'] for r in a)&set(r['line_id'] for r in b) for a,b in zip(left,right))
        if overlap:
            return {'status':'unavailable','reason':'目标与参照共享交易行，无法视为独立切片'}
        groups=[{'current':aggregate(a),'baseline':aggregate(b)} for a,b in (left,right)]
        return {'status':'ok','target':groups[0],'reference':groups[1],
                'note':'两切片仅作同期描述；规模、促销及趋势未必可比，不能识别因果增量'}

    def get_price_promotion_details(self, node):
        current,baseline=self.rows(node)
        output=[]
        product_rows=defaultdict(lambda: [[0,0],[0,0]])
        for side,rows in enumerate((current,baseline)):
            orders={r['id']:r for r in rows}
            output.append({'orders':len(orders),'orders_with_discount':sum(r['discount']>0 for r in orders.values()),
                           'full_order_discount_fen':sum(r['discount'] for r in orders.values())})
            for row in rows:
                totals=product_rows[row['product']][side]
                totals[0]+=row['qty'];totals[1]+=row['line_paid']
        return {'status':'ok','current':output[0],'baseline':output[1],
                'products':[{'name':name,'current_units':a[0],'baseline_units':b[0],
                             'actual_unit_fen':round(a[1]/a[0],2) if a[0] else None,
                             'baseline_unit_fen':round(b[1]/b[0],2) if b[0] else None}
                            for name,(a,b) in sorted(product_rows.items())],
                'limitations':['优惠为命中商品所在的整单口径，不可作为商品行优惠累加','优惠承担方、规格与实际成本须查配置']}

    def get_fulfillment_experience(self, node):
        view = self.rows(node)
        output = []
        lo = min(self.sales['scope']['current'] + self.sales['baseline_dates'])
        hi = max(self.sales['scope']['current'] + self.sales['baseline_dates'])
        records = {r['order_id']:r for r in self.connection.execute("""
            SELECT s.*, o.day FROM service_observations s JOIN orders o ON o.id=s.order_id
            WHERE o.day BETWEEN ? AND ? AND o.scenario IN (?, 'base')
        """,(lo,hi,self.case['scenario']))}
        refund_reasons=defaultdict(Counter)
        for r in self.connection.execute("""SELECT r.reason,r.amount,r.line_id FROM refunds r
                WHERE r.status='success' AND (r.available_day<? OR (r.available_day=? AND r.available_minute<=?))""",
                (TODAY,TODAY,self.sales['watermark'])):
            refund_reasons[r['line_id']][r['reason']]+=r['amount']
        for rows in view:
            ids={r['id'] for r in rows}
            observed=[records[i] for i in sorted(ids) if i in records and
                      (records[i]['day']<TODAY or records[i]['ready_minute']<=self.sales['watermark'])]
            waits=sorted(r['wait_minutes'] for r in observed)
            reasons=Counter()
            for row in rows:reasons.update(refund_reasons[row['line_id']])
            feedback=Counter(r['feedback'] for r in observed if r['feedback'] and
                             (r['day']<TODAY or r['feedback_minute']<=self.sales['watermark']))
            output.append({'order_count':len(ids),'observed_orders':len(observed),
                           'coverage':len(observed)/len(ids) if ids else None,
                           'wait_p90_minutes':waits[math.ceil(.9*len(waits))-1] if waits else None,
                           'feedback_samples':dict(feedback),'refund_fen_by_reason':dict(reasons)})
        return {'status':'partial','current':output[0],'baseline':output[1],
                'missing':['未支付取消与流失','完整客服工单','全量出杯和评价覆盖'],
                'refund_basis':'截至诊断时点已知的成功退款，回记原交易'}

    def get_customer_cohorts(self, node):
        identity={r['order_id']:r['customer_id'] for r in self.connection.execute('SELECT * FROM analysis_customer_ids')}
        result=[];samples=[]
        for rows in self.rows(node):
            order_ids={r['id'] for r in rows}
            customers=Counter(identity[i] for i in order_ids if i in identity)
            samples.append(set(customers))
            result.append({'labels':dict(Counter({label:len({r['id'] for r in rows if r['customer']==label})
                                                 for label in ('新客','老客','未识别')})),
                           'identified_orders':sum(customers.values()),'orders':len(order_ids),
                           'coverage':sum(customers.values())/len(order_ids) if order_ids else None,
                           'identified_customers':len(customers),
                           'repeat_in_window':sum(n>1 for n in customers.values())})
        adequate=all(r['coverage'] is not None and r['coverage']>=.5 for r in result)
        return {'status':'partial','current':result[0],'baseline':result[1],
                'overlap_identified':len(samples[0]&samples[1]) if adequate else None,
                'note':'模拟身份只覆盖部分订单；两期重合与窗内重复不是全客群留存率'}

    def matched_funnel(self, node):
        window=self.sales['scope']
        filters={**self.filters,**node.get('filters',{})}
        expected=set(filters)-{'channel','hour'}
        channel=filters.get('channel')
        if expected or not channel or channel=='店内收银' or len(window['current'])!=1 or len(self.sales['baseline_dates'])!=1:
            return {'status':'unavailable','reason':'仅支持整渠道的可比完整小时；无店内客流或切片访问数据'}
        lo,hi=node.get('minutes',[window['start'],window['end']])
        if 'hour' in filters:
            start=int(filters['hour'].split(':')[0])*60
            lo,hi=max(lo,start),min(hi,start+60)
        lo,hi=(max(lo,window['start'])+59)//60,min(hi,window['end'],self.sales['watermark'])//60
        if lo>=hi:return {'status':'unavailable','reason':'没有两边均完整的小时'}
        totals=[]
        pair=self.rows(node)
        for day,entries in zip([window['current'][0],self.sales['baseline_dates'][0]],pair):
            scenario=self.case['scenario'] if day==TODAY else 'base'
            records=self.connection.execute("""SELECT * FROM traffic WHERE scenario=? AND day=?
                AND channel=? AND hour>=? AND hour<?""",(scenario,day,channel,lo,hi)).fetchall()
            count=len({r['id'] for r in entries if lo*60<=r['minute']<hi*60})
            if len(records)!=hi-lo or any(r['coverage']!=1 for r in records) or sum(r['paid_orders'] for r in records)!=count:
                return {'status':'unavailable','reason':'存在无覆盖小时或支付订单口径无法对齐'}
            totals.append((sum(r['visits'] for r in records),count))
        return {'status':'ok','window':[lo*60,hi*60],'channel':channel,
                'actual_visits':totals[0][0],'actual_orders':totals[0][1],
                'baseline_visits':totals[1][0],'baseline_orders':totals[1][1],
                'visit_unit':'模拟小时会话',
                'current_visit_source':'独立模拟平台访问' if self.case['scenario']=='delivery_check'
                                       and channel=='美团外卖' and 12<=lo<hi<=16 else '由模拟订单反推',
                'baseline_visit_source':'由模拟订单反推','independent_acquisition_evidence':False}

    def ad_links(self, node, plan=None, creative=None):
        current,_=self.rows(node)
        lines=defaultdict(int)
        for r in current:
            if r['channel']=='抖音到店':lines[r['id']]+=r['net']
        groups=defaultdict(lambda: {'orders':0,'net_fen':0})
        links=self.connection.execute("""SELECT l.*,o.day FROM voucher_store_links l
            JOIN orders o ON l.order_id=o.id WHERE o.scenario IN (?, 'base')""",(self.case['scenario'],))
        for link in links:
            if ((plan is None or link['plan']==plan) and (creative is None or link['creative']==creative)
                    and link['order_id'] in lines and (link['day']<TODAY or link['available_minute']<=self.sales['watermark'])):
                row=groups[(link['plan'],link['creative'])]
                row['orders']+=1;row['net_fen']+=lines[link['order_id']]
        return {'status':'partial' if groups else 'missing','eligible_store_orders':len(lines),
                'linked_orders':sum(r['orders'] for r in groups.values()),
                'groups':[{'plan':p,'creative':c,**r} for (p,c),r in sorted(groups.items())],
                'note':'已观测核销关联样本，不能外推为全店收入或投放增量'}

    def compare_after_action(self, action_id, minutes):
        from .tools import ledger
        if type(minutes) is not int or not 15<=minutes<=180:
            raise ValueError('观察时长须在15到180分钟之间')
        action=self.connection.execute('SELECT * FROM actions WHERE id=? AND case_id=?',(action_id,self.case['id'])).fetchone()
        event=self.connection.execute("""SELECT payload FROM audit WHERE entity='action' AND entity_id=?
            AND action='done' ORDER BY id DESC LIMIT 1""",(action_id,)).fetchone()
        if not action or action['status']!='done' or not event:
            return {'status':'unavailable','reason':'没有该诊断下已完成的行动及执行记录'}
        payload=json.loads(event[0]);at=payload.get('replay_minute');now_min=int(setting(self.connection,'minute'))
        if at is None or at-minutes<480 or at+minutes>min(1320,now_min) or self.case['scenario']=='stale':
            return {'status':'awaiting_window','reason':'缺少可信的前后完整营业窗口或执行时间'}
        def collect(start,end):
            rows=ledger(self.connection,self.case['scenario'],[TODAY],start,end,now_min,'today')
            return aggregate(r for r in rows if all(r[k]==v for k,v in self.filters.items()))
        return {'status':'ok','before_window':[at-minutes,at],'after_window':[at,at+minutes],
                'before':collect(at-minutes,at),'after':collect(at,at+minutes),
                'note':'同范围前后对比，不能区分行动和同期外部变化'}

    def assess_hypothesis_evidence(self, node, events):
        from .agent import assess
        from .skills import LEGACY_CATALOG, LEGACY_NAMES
        rows_a,rows_b=self.rows(node)
        filters={**self.filters,**node.get('filters',{})}
        if not node:
            sales=self.sales
        else:
            from .tools import DIMENSIONS
            sales={**self.sales,'filters':filters,'delta':aggregate(rows_a)['net_fen']-aggregate(rows_b)['net_fen'],'dimensions':{}}
            lo,hi=node.get('minutes',[0,1440]); window=self.sales['scope']
            sales['scope']={**window,'start':max(lo,window['start']),'end':min(hi,window['end'])}
            for dim in DIMENSIONS:
                names={r[dim] for r in rows_a+rows_b}
                sales['dimensions'][dim]=[{'name':name,'delta':sum(r['net'] for r in rows_a if r[dim]==name)-
                                           sum(r['net'] for r in rows_b if r[dim]==name)} for name in sorted(names)]
        current_categories={r['category1'] for r in rows_a+rows_b}
        current_channels={r['channel'] for r in rows_a+rows_b}
        aligned=[]
        lo,hi=node.get('minutes',[0,1440])
        if 'hour' in filters:
            hour=int(filters['hour'].split(':')[0])*60
            lo,hi=max(lo,hour),min(hi,hour+60)
        if node or 'hour' in filters:
            window=sales['scope']
            sales={**sales,'scope':{**window,'start':max(lo,window['start']),'end':min(hi,window['end'])}}
        for event in events:
            if event.get('category') not in ('全部',None,*current_categories) or event.get('channel') not in ('全部',None,*current_channels):
                continue
            aligned.append({**event,'aligned':event['aligned'] and event['start_minute']<hi and event['end_minute']>lo})
        candidates,evidence=assess(sales,aligned,LEGACY_CATALOG)
        present={r['id']:r for r in evidence}
        period_days=self.sales['scope']['current']
        baseline_days=self.sales['baseline_dates']
        for candidate in candidates:
            candidate['skill_id']=LEGACY_NAMES[candidate['skill']]
            candidate['causal']=False
            event=present[candidate['evidence_ids'][0]]
            if not event.get('aligned') or event['day'] not in period_days:continue
            slot=period_days.index(event['day'])
            if slot>=len(baseline_days):continue
            window=self.sales['scope']
            upper=window['end'] if slot==len(period_days)-1 else 1320
            start,stop=max(lo,window['start'],event['start_minute']),min(hi,upper,event['end_minute'])
            def subtotal(rows,day):
                return sum(r['net'] for r in rows if r['day']==day and start<=r['minute']<stop
                           and event.get('channel') in ('全部',None,r['channel'])
                           and event.get('category') in ('全部',None,r['category1']))
            affected=subtotal(rows_a,event['day'])-subtotal(rows_b,baseline_days[slot])
            candidate['event_window_delta_fen']=affected
            decreases=event['type'] in ('stock_warning','supply','weather','channel_pause','service')
            if candidate['status']=='supported' and (abs(affected)<100 or decreases and affected>=0):
                candidate['status']='hypothesis'
                candidate['reason']='事件实际覆盖窗口未见与假设方向相符的金额变化，仍需核对其他因素。'
        return {'candidates':candidates,'evidence':evidence,'causal_attribution':'not_identified'}

    def request_owner_clarification(self, candidates, events):
        supply = next((r for r in candidates if r['skill']=='supply' and r['status']=='hypothesis'),None)
        checked_supply=supply or next((r for r in candidates if r['skill']=='supply' and r['status']=='refuted'
                                       and any(e['type']=='supply_clear' and e['id'] in r['evidence_ids'] for e in events)),None)
        online=next((row for row in sorted(self.sales['dimensions']['channel'],key=lambda row:row['delta'])
                     if row['name']!='店内收银' and self.sales['delta']<=-2500 and
                     row['delta']<=self.sales['delta']*.6),None)
        checked={'unknown','none','supply_clear','supply'}
        def covers(event):
            window=self.sales['scope']
            if event['day'] != window['current'][-1]:return False
            if checked_supply:
                target=checked_supply['scope']
                return event.get('category') in ('全部',target['category']) and event.get('channel') in ('全部',target['channel']) and event['day']==target['day'] and event['start_minute']<=max(target['start'],window['start']) and event['end_minute']>=min(target['end'],window['end'])
            target_channel=self.filters.get('channel') or (online or {}).get('name')
            return event.get('category') in ('全部',self.filters.get('category1')) and event.get('channel') in ('全部',target_channel) and event['start_minute']<=window['start'] and event['end_minute']>=window['end']
        if any(e['type'] in checked and e['aligned'] and covers(e) for e in events):
            return {'status':'answered','question':None,'options':[]}
        if supply:
            name=supply['scope']['category']
            return {'status':'awaiting_input','question':f'对应时段{name}是否确实缺料或停售？',
                    'options':['确有缺料或停售','正常可售','记不清'],'scope':supply['scope']}
        if not any(r['status']=='supported' for r in candidates) and self.sales['delta']<=-2500:
            if online:
                channel=online['name']
                return {'status':'awaiting_input','question':f'{channel}下滑最明显。对应时段有暂停接单或修改营业设置吗？',
                        'options':['确认暂停接单','正常接单','记不清'],
                        'scope':{**self.sales['scope'],'channel':channel}}
            return {'status':'awaiting_input','question':'对应时段是否有临时闭店、暂停接单或线下活动？',
                    'options':['有临时变化','无特别情况','记不清'],'scope':self.sales['scope']}
        return {'status':'not_needed','question':None,'options':[]}

    def save_analysis_step(self, step):
        self.steps.append(step)
        return {'status':'queued_for_revision','step_id':step['id']}
