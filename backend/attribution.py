"""Bounded investigation of revenue changes. Main chat owns routing and delivery."""
from .skills import LEGACY_CATALOG
from .attribution_harness import collect, synthesis
from .tools import DIMENSIONS, PERIODS, ToolRunner
from .merchandising import review_topics
from .external_feed import relevance as external_relevance
FACTOR_LABELS = {
    'paid_orders_effect':'支付订单数',
    'ticket_paid_effect':'每单商品实收',
    'refund_effect':'成功退款',
}
KEYWORDS = {
    'advertising-chain': ('广告','投流','素材','投产','ROAS','roi','核销'),
    'customer-retention': ('老客','新客','复购','回访','会员'),
    'basket-price-mix': ('定价','折扣','促销','活动价','价格','优惠','客单'),
    'fulfillment-refund': ('退款','质量','服务','等太久','出杯','投诉','客服','差评'),
    'supply-substitution': ('缺料','停售','可售','库存'),
    'channel-acquisition': ('外卖','渠道','转化','流量','接单'),
    'weather-calendar': ('天气','下雨','节假日','调休'),
    'district-competition': ('竞品','商圈','施工','市集'),
    'external-factors': ('外部','学校','周边','热点','节日','同行','趋势','人流'),
    'action-verification': ('验证效果','行动后','建议效果'),
}


class Investigation:
    def __init__(self, connection, case, *, memory_context=None):
        self.case = case
        self.memory_context = memory_context or {}
        self.knowledge_hits = []
        self.knowledge_mode = None
        self.runner = ToolRunner(connection,case['scenario'],case['as_of'],case=case)
        self.catalog = set()
        self.cache = {}
        self.graph = []
        self.mechanism_checks = {}
        self.local_reviews = []
        self.plan = {}

    def load(self, name, reason):
        if name not in self.catalog:
            self.runner.call('load_skill',name=name,version=1)
            self.runner.trace[-1]['decision_reason']=reason
            self.catalog.add(name)

    def step(self, kind, parent, scope, result, reason, reference):
        item={'id':f'node-{len(self.graph)+1}','parent_id':parent,'type':kind,'scope':scope,
              'reason':reason,'result':result,'evidence_ref':reference}
        self.graph.append(item)
        self.runner.call('save_analysis_step',step={k:v for k,v in item.items() if k!='result'})
        return item['id']

    def tool_step(self, tool, kind, parent, node, reason, **params):
        out=self.runner.call(tool,node=node,**params)
        ref=self.runner.trace[-1].get('evidence_ref')
        return out,self.step(kind,parent,node,out,reason,ref)

    def run(self):
        from .agent import important,money,signed
        from .shop_memory import recall_refs
        case=self.case; runner=self.runner; period=case['period']
        memory_refs=recall_refs(self.memory_context)
        if not period:
            return {'status':'awaiting_scope','question':'要分析哪个周期的销售额？','options':list(PERIODS),
                    'nodes':[{'name':'绑定任务与范围','status':'awaiting_input'}],'trace':[]}
        self.load('scope-quality-baseline','验证诊断口径与来源水位')
        context=runner.call('get_analysis_context')
        sales=context.get('sales',{})
        quality=runner.call('check_data_quality') if sales else {}
        external_context=None
        external_ref=None
        selected=runner.c.execute('SELECT source_id FROM case_external_refs WHERE case_id=?',(case['id'],)).fetchone()
        if selected and sales.get('scope'):
            source=runner.call('get_external_evidence',source_id=selected['source_id'])
            if source.get('item'):
                item=source['item']
                boundary=external_relevance(item,sales['scope'],case['as_of'])
                external_context={'item':item,**boundary}
                external_ref=runner.trace[-1]['evidence_ref']
        if not quality.get('eligible'):
            reason='销售或基线尚不完整，恢复来源后再判断经营变化。'
            if external_context:
                reason=external_context['statement']+reason
            return {'status':'data_blocked','summary':reason,'sales':sales,'external_context':external_context,
                    'nodes':[{'name':'数据质量门控','status':'degraded'}],'trace':runner.trace,'candidates':[],'actions':[],
                    'memory_recall':memory_refs,'knowledge_matches':[]}
        requested=[name for name,words in KEYWORDS.items()
                   if any(word.casefold() in case['question'].casefold() for word in words)]
        business_topics=review_topics(case['question'])
        requested.extend(business_topics or (['launch-review','promotion-review'] if period in ('week','month') else []))
        self.plan={'question':case['question'].rsplit('\n续问：',1)[-1],
                   'period':period,'dates':sales['scope']['current'],'baseline_dates':sales['baseline_dates'],
                   'minutes':[sales['scope']['start'],sales['scope']['end']],'filters':runner.analysis.filters,
                   'metric':sales['metric'],'snapshot_id':context['snapshot_id'],
                   'direction':'down' if sales['delta']<0 else 'up' if sales['delta']>0 else 'flat',
                   'focus_skills':requested}
        self.load('quick-triage','先扫描汇总，生成少量高价值分支')
        self.load('revenue-factor-decomposition','对账净销售额三因素')
        triage,events,knowledge,lanes=collect(self,self.plan)
        if triage.get('error'):
            return {'status':'data_blocked','summary':'交易快扫未完成，请重试同一诊断范围。','sales':sales,
                    'trace':runner.trace,'candidates':[],'actions':[],'memory_recall':memory_refs,
                    'nodes':[{'name':'交易快扫','status':'degraded'}]}
        root=self.step('triage',None,{'filters':runner.analysis.filters},triage,'金额定位和纵向公式浅扫',
                       lanes['internal']['tool_refs']['get_triage_summary'])
        symptom='drop' if sales['delta']<0 else 'growth' if sales['delta']>0 else 'any'
        recalled=[row for row in self.memory_context.get('experiences',[])
                  if symptom=='any' or row['symptom'] in (symptom,'any')]
        self.memory_context={**self.memory_context,'experiences':recalled}
        recall={'rows':recalled,'note':'主 Agent 传入的历史排查路径'}
        self.load('hypothesis-validation','核对当期证据质量、适用范围与反证')
        review,_=self.tool_step('assess_hypothesis_evidence','verification',root,{},'核验初始候选',events=events)
        candidates=review.get('candidates',[])
        evidence=review.get('evidence',[])
        ranked=runner.call('rank_candidate_branches',triage=triage,events=evidence)
        if external_context:
            self.step('verification',root,{},external_context,external_context['statement'],external_ref)
        domain=dict.fromkeys(requested)
        self.knowledge_hits=knowledge.get('hits',[])
        self.knowledge_mode=knowledge.get('mode')
        runner.analysis.events={event['id']:event for event in evidence}
        for item in candidates:
            if item['status']!='refuted':
                domain.setdefault(item['skill_id'])
        from .react_agent import AttributionLoop
        investigation=AttributionLoop(self,ranked,triage,evidence,root,domain,requested,candidates).run()
        candidates,conclusions=synthesis(candidates,self.mechanism_checks,self.local_reviews)
        self.load('clarification-planning','根据最终证据决定是否追问一个会改变结论的现场事实')
        question=runner.call('request_owner_clarification',candidates=candidates,events=evidence)
        launches=self.cache.get('get_launch_performance')
        promotions=self.cache.get('get_promotion_review')
        self.load('action-verification','附上复查条件和指标')
        supported=[r for r in candidates if r['status']=='supported']
        actions=[]
        for item in supported:
            if any(a['skill']==item['skill'] for a in actions):continue
            actions.append({'title':item['action'],'skill':item['skill'],'evidence_ids':item['evidence_ids'],'owner':'店主',
                            'due':'下一完整观察窗口前','success_metric':'复核同范围净销售额、订单与退款',
                            'stop_rule':'证据冲突或履约能力不足时停止扩大动作'})
        if not actions:
            actions.append({'title':'先核对变动切片对应时段的可售、接单和服务情况，再判断是否需要调整备料',
                            'skill':'quick-triage','evidence_ids':[],'owner':'店主','due':'下一完整窗口前',
                            'success_metric':'获得一条同范围的现场事实','stop_rule':'缺少证据时继续观察'})
        if self.cache.get('ads') and 'error' not in self.cache['ads']:
            action=next(s for s in LEGACY_CATALOG if s['name']=='advertising')
            actions.append({'title':action['action'],'skill':'advertising','evidence_ids':[],'owner':'投放负责人',
                            'due':'下一轮投放复盘','success_metric':'核对计划与可映射核销记录',
                            'stop_rule':'映射缺失或覆盖不足时先补证据'})
        if business_topics:
            for topic,review in [('launch-review',launches),('promotion-review',promotions)]:
                rows=(review or {}).get('rows') or []
                if topic not in business_topics or not rows:
                    continue
                action=review['new_product_idea'] if topic=='launch-review' else rows[0]['advice']
                actions.insert(0,{'title':action,'skill':topic,'owner':'店主','due':'下一轮试卖或活动前',
                                  'evidence_ids':review.get('source_refs',[]),
                                  'success_metric':'复查净销售额、退款和同范围对照',
                                  'stop_rule':'样本不足或履约受限时先暂停扩大范围'})
        factors=triage['formula']['components']
        summary=f"{PERIODS[period]}净销售额 {money(sales['actual'])}，较可比基线 {signed(sales['delta'])}。"
        if investigation['selected']:
            top=investigation['selected'][0]
            summary+=f"先看{DIMENSIONS[top['dimension']]}「{top['name']}」（{signed(top['delta_fen'])}）。"
        summary+='金额拆解：'+'、'.join(f"{FACTOR_LABELS[p['factor']]} {signed(p['effect'])}" for p in factors)+'。'
        if supported:
            strongest={}
            for item in supported:
                strongest.setdefault(item['lane'],item)
            for lane,item in strongest.items():
                source='店内记录' if lane=='internal' else '外部观测'
                summary+=f"同期{source}显示「{item['fact'].rstrip('。')}」。"
            if conclusions['assessment']=='multiple_supported':
                summary+='两个因素可能同时作用，现有数据无法拆出各自造成的金额。'
        else:
            summary+='经营原因仍待核验。'
        excluded=next((row for row in candidates if row['status']=='refuted'
                       and '不重叠' in row['reason']
                       and runner.analysis.events.get(row['evidence_ids'][0],{}).get('type')=='competitor'),None)
        if excluded:
            summary+='竞品优惠的生效时间不在观察窗内，已排除这条解释。'
        if self.cache.get('ads') and 'error' not in self.cache['ads']:
            links=self.cache['ads']['store_links']
            summary+=f"广告仅关联到 {links['linked_orders']}/{links['eligible_store_orders']} 笔可比范围内的抖音到店订单，仅代表关联样本。"
        focused=[]
        if 'launch-review' in business_topics and launches:
            rows=launches.get('rows',[])
            focused.append('新品：'+'；'.join(f"{r['name']}净额 {money(r['net_fen'])}，建议{r['recommendation']}" for r in rows)+'。'
                           if rows else '当前范围没有匹配的上新记录。')
        if 'promotion-review' in business_topics and promotions:
            if promotions.get('finished'):
                focused.append(f"已结束活动 {promotions['finished']} 场，{promotions['goals_met']} 场达标。"
                               f"有可比基线的 {promotions['comparable_finished']} 场中，"
                               f"{promotions['observed_improving']} 场同口径净额较同期高出 5% 以上。")
            elif promotions.get('rows'):
                focused.append('当前活动仍在运行，可先看核销目标进度和同期净额。')
            else:
                focused.append(promotions.get('note','当前范围没有匹配的活动记录。'))
        if focused:
            summary=''.join(focused)+summary
        if external_context:
            item=external_context['item']
            summary=f"「{item['title']}」：{external_context['statement']} "+summary
        has_question=bool(question.get('question'))
        return {'status':'awaiting_input' if has_question else 'completed','summary':summary,'sales':sales,
                'groups':important(sales),'candidates':candidates,'evidence':evidence,'question':question.get('question'),
                'options':question.get('options',[]),'clarification':question,'actions':actions,'memory_matches':recall,
                'memory_recall':memory_refs,'knowledge_matches':self.knowledge_hits,'knowledge_mode':self.knowledge_mode,
                'ads':self.cache.get('ads'),'funnel':self.cache.get('funnel'),'skills':sorted(self.catalog),
                'merchandising':{'launches':launches,'promotions':promotions} if launches or promotions else None,
                'external_context':external_context,
                'nodes':[{'name':name,'status':'completed'} for name in ('绑定任务与冻结快照','内部快扫与外部取证并行','横纵交替下钻','同窗口交叉核验')]
                         +[{'name':'生成澄清或行动建议','status':'awaiting_input' if has_question else 'completed'}],
                'factor_decomposition':triage['formula'],'investigation':{**investigation,'graph':self.graph,
                    'baseline_id':context['baseline_id'],'snapshot_id':context['snapshot_id'],
                    'plan':self.plan,'lanes':lanes,'synthesis':conclusions},
                'trace':runner.trace,'limitations':['经营信号与交易为模拟数据','金额分解是对账；候选因素不分摊因果金额']}
