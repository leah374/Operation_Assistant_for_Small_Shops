"""Bounded ReAct-style attribution controller over approved, scoped actions."""
from time import monotonic

from .model_gateway import invoke
from .tools import DIMENSIONS, TOOL_CATALOG

MAX_ROUNDS = 20
MAX_BRANCHES = 3
MAX_MODEL_CALLS = 5
MODEL_BUDGET_SECONDS = 35
FOLLOW_UPS = {
    'paid_orders_effect': ('channel','hour','category1','product','customer'),
    'ticket_paid_effect': ('product','category2','discount_class','channel','amount_band'),
    'refund_effect': ('channel','hour','product','category1'),
}
FOLLOW_METRIC = {'paid_orders_effect':'paid_orders_effect',
                 'ticket_paid_effect':'paid_fen','refund_effect':'refund_fen'}
SPECIALISTS = {
    'advertising-chain': [('get_ad_performance',{})],
    'customer-retention': [('get_customer_cohorts',{})],
    'fulfillment-refund': [('get_fulfillment_experience',{}),
                           ('decompose_metric',{'formula':'refund-count-amount-v1'})],
    'basket-price-mix': [('get_price_promotion_details',{}),
                         ('decompose_metric',{'formula':'ticket-items-price-v1'}),
                         ('decompose_metric',{'formula':'average-price-mix-v1'})],
    'channel-acquisition': [('get_funnel',{}),
                            ('decompose_metric',{'formula':'online-orders-funnel-v1'})],
    'supply-substitution': [('compare_windows',{})],
    'launch-review': [('get_launch_performance',{})],
    'promotion-review': [('get_promotion_review',{})],
}


class AttributionLoop:
    def __init__(self, investigation, ranked, triage, events, root_id, domain, requested, candidates):
        self.inv=investigation;self.ranked=ranked;self.triage=triage;self.events=events;self.root_id=root_id
        self.selected=[];self.branch=None;self.closed=[];self.decisions=[]
        self.stop_reason=None;self.route={'status':'rules','selected_by':'rules'}
        self.domain=domain;self.requested=requested;self.candidates=candidates
        self.done_tools=set()
        self.model_calls=0;self.model_status=None
        self.model_deadline=monotonic()+MODEL_BUDGET_SECONDS
        self._deduplicate_branches()

    def _deduplicate_branches(self):
        seen=set();unique=[]
        for row in self.ranked:
            pair=self.inv.runner.analysis.rows({'filters':row['filters']})
            key=tuple(frozenset(x['line_id'] for x in rows) for rows in pair)
            if key not in seen:
                seen.add(key);unique.append(row)
        self.ranked=unique

    def _model(self, slot, context):
        from .model_gateway import request_timeout
        remaining=self.model_deadline-monotonic()
        if self.model_status and self.model_status!='ok':
            return {'status':self.model_status,'output':None}
        if self.model_calls>=MAX_MODEL_CALLS or remaining<=1:
            return {'status':'model_budget','output':None}
        self.model_calls+=1
        with request_timeout(remaining):
            result=invoke(slot,context)
        self.model_status=result.get('status')
        return result

    def _shortlist(self):
        response=self._model('attribution_router',{'question':self.inv.case['question'],
                         'ranked_branches':self.ranked[:12], 'budget':MAX_BRANCHES,
                         'snapshot_id':self.triage['snapshot_id']})
        ids=(response.get('output') or {}).get('branch_ids')
        index={r['id']:r for r in self.ranked[:12]}
        valid=(response.get('status')=='ok' and isinstance(ids,list) and
               0<len(ids)<=MAX_BRANCHES and
               all(isinstance(x,str) and x in index for x in ids) and len(set(ids))==len(ids) and
               len({index[x]['dimension'] for x in ids})==len(ids))
        if valid:
            picked=[index[x] for x in ids]
            rest=[r for r in self.ranked if r['id'] not in ids]
            self.ranked=picked+rest
        self.route={'status':response.get('status'),
                    'selected_by':'validated_model' if valid else 'rules'}

    def _specialist_options(self):
        options=[];seen=set()
        for skill in self.domain:
            for tool,params in SPECIALISTS.get(skill,[]):
                key=(tool,tuple(params.items()))
                if key in self.done_tools or key in seen:
                    continue
                if params.get('formula')=='online-orders-funnel-v1' and self.inv.cache.get('funnel',{}).get('status')!='ok':
                    continue
                seen.add(key)
                options.append({'id':'check:'+skill+':'+params.get('formula',tool),'kind':'specialist',
                                'skill':skill,'tool':tool,'params':params,'key':key,
                                'requested':skill in self.requested,'description':TOOL_CATALOG[tool]['description']})
                # Each observation can unlock the next check in this method.
                break
        return options

    def _mechanism_options(self):
        options=[]
        events={event['id']:event for event in self.events}
        for lane in ('internal','external'):
            pool=[row for row in self.candidates if row['status']!='refuted'
                  and (row['skill']=='external-demand')==(lane=='external')
                  and row['evidence_ids'][0] not in self.inv.mechanism_checks]
            pool.sort(key=lambda row:(row['skill_id'] not in self.requested,row['status']!='supported',
                                      events[row['evidence_ids'][0]]['type'] in ('peer','stock_warning'),
                                      -abs(row.get('event_window_delta_fen',row['affected_delta']))))
            for row in pool[:2]:
                event_id=row['evidence_ids'][0]
                event=events[event_id]
                lane_checked=any(check['lane']==lane for check in self.inv.mechanism_checks.values())
                options.append({'id':f'verify-{lane}:{event_id}','kind':'mechanism','event_id':event_id,
                                'lane':lane,'skill':'external-factors' if lane=='external' else row['skill_id'],
                                'tool':'compare_event_windows','required':not lane_checked,
                                'description':f"核对{row['title']}（{event['type']}）的事件窗口及互斥参照"})
        return options

    def _options(self):
        branch=self.branch
        if not branch:
            used={r['dimension'] for r in self.selected}
            choices=[r for r in self.ranked if r['dimension'] not in used][:6]
            options=[{'id':'open:'+r['id'],'kind':'open','branch_id':r['id'],
                      'skill':'horizontal-drilldown','tool':'split_metric_by_dimension',
                      'description':f"{DIMENSIONS[r['dimension']]} {r['name']} 变化 {r['delta_fen']} 分；先定位父维度",
                      'priority':r['priority']} for r in choices] if len(self.selected)<MAX_BRANCHES else []
            specialist=self._specialist_options()
            planned_reviews=[item for item in specialist if item['requested'] and
                             item['skill'] in {'launch-review','promotion-review'}]
            if planned_reviews:
                return planned_reviews
            mechanisms=self._mechanism_options()
            options=mechanisms+specialist+options
            can_end=(self.closed or not choices) and not any(
                x.get('requested') or x.get('required') for x in options)
            if can_end:
                options.append({'id':'finish','kind':'finish','description':'交叉核验已覆盖可检验线索，保留其余待查项'})
            return options
        stage=branch['stage'];r=branch['row']
        if stage=='opened':
            return [{'id':'decompose:'+r['id'],'kind':'decompose','skill':'revenue-factor-decomposition',
                     'tool':'decompose_metric','description':'在此切片内拆订单、每单商品实收和退款'}]
        if stage=='decomposed':
            locked=set(self.inv.runner.analysis.filters)|set(r['filters'])
            dims=[d for d in FOLLOW_UPS[branch['factor']] if d not in locked][:3]
            options=[{'id':'follow:'+r['id']+':'+d,'kind':'follow','dimension':d,
                      'skill':'horizontal-drilldown','tool':'split_metric_by_dimension',
                      'description':f"沿{DIMENSIONS[d]}定位{branch['factor']}的变化"} for d in dims]
            if not dims:
                options.append({'id':'close:'+r['id'],'kind':'close','description':'没有合法的进一步切片'})
            return options
        if stage=='followed' and branch.get('focused_scope'):
            return [{'id':'refine:'+r['id'],'kind':'refine','skill':'revenue-factor-decomposition',
                     'tool':'decompose_metric','description':'在子切片内按上一轮的主要因素继续纵向拆解'}]
        if stage in ('followed','refined'):
            options=[]
            if self.events and not branch.get('verified'):
                options.append({'id':'verify:'+r['id'],'kind':'verify','skill':'hypothesis-validation',
                                'tool':'assess_hypothesis_evidence','description':'核对事件时间、范围、方向和反证'})
            alternate=next((x for x in self.triage['dimensions'][r['dimension']] if x['name']!=r['name']),None)
            if alternate and not branch.get('compared'):
                options.append({'id':'compare:'+r['id'],'kind':'compare','skill':'horizontal-drilldown',
                                'tool':'compare_control_slices','description':'比较同维度互斥参照切片'})
            if not options or branch.get('verified'):
                options.append({'id':'close:'+r['id'],'kind':'close','description':'当前路径已完成金额下钻'})
            return options
        return []

    def _fallback(self, options):
        explicit=next((x for x in options if x.get('requested')),None)
        if explicit:return explicit
        mandatory_check=next((x for x in options if x.get('required')),None)
        if mandatory_check:return mandatory_check
        finish=next((x for x in options if x['kind']=='finish'),None)
        if finish and self.closed and self.selected:
            root_delta=abs(self.triage['formula']['delta'])
            concentration=abs(self.selected[0]['delta_fen'])
            if root_delta>=2500 and concentration>=.7*root_delta:
                return finish
        for kind in ('open','decompose','follow','refine','verify','compare','close','specialist','finish','mechanism'):
            option=next((x for x in options if x['kind']==kind),None)
            if option:return option
        return None

    def _observe(self, result):
        if not isinstance(result,dict):return {'status':'invalid'}
        brief={k:result[k] for k in ('status','error','message','edge','parent_delta','delta','reconciliation_error','first_material_bucket','judgment','event_id','formula')
               if k in result}
        if 'components' in result:
            brief['components']=[{'factor':x['factor'],'effect':x['effect']} for x in result['components']]
        if 'rows' in result and isinstance(result['rows'],list):
            brief['top_rows']=[{k:x[k] for k in ('name','delta','channel','visits','orders') if k in x}
                               for x in result['rows'][:4]]
        if 'window' in result:
            brief['window']=result['window']
        for key in ('channel','actual_visits','actual_orders','baseline_visits','baseline_orders',
                    'current_visit_source','independent_acquisition_evidence'):
            if key in result:
                brief[key]=result[key]
        if 'candidates' in result:
            brief['candidates']=[{k:x[k] for k in ('skill','status','evidence_ids','event_window_delta_fen') if k in x}
                                 for x in result['candidates'][:5]]
        for key in ('reason','note','missing','store_links'):
            if key in result:brief[key]=result[key]
        if isinstance(result.get('current'),dict):
            brief['current']=result['current'];brief['baseline']=result.get('baseline')
        if result.get('event_id') and result.get('active'):
            brief['active_delta_fen']=result['active']['delta_fen']
            brief['control_delta_fen']=[{'slice':row['slice'],'delta':row['delta_fen']} for row in result['controls']]
        if 'groups' in result:
            brief['groups']={k:v[:2] for k,v in result['groups'].items()}
        return brief

    def _choose(self, options, round_number):
        from .skills import load_skill
        skill_guidance={name:load_skill(name)['instructions'] for name in sorted({x['skill'] for x in options if x.get('skill')})}
        context={'question':self.inv.case['question'],'snapshot_id':self.triage['snapshot_id'],
                 'round':round_number,'remaining_rounds':MAX_ROUNDS-round_number+1,
                 'scope':{'period':self.inv.case['period'],'filters':self.inv.runner.analysis.filters},
                 'focus_skills':self.inv.plan['focus_skills'],
                 'mechanisms':[{'lane':check['lane'],'observation':self._observe(check['result'])}
                               for check in self.inv.mechanism_checks.values()],
                 'triage':self._observe(self.triage['formula']),
                 'events':[{k:e.get(k) for k in ('id','type','status','aligned','category','channel')}
                           for e in self.events[:8]],
                 'selected_branches':[{'id':r['id'],'delta_fen':r['delta_fen']} for r in self.selected],
                 'observations':[{'action_id':d['action_id'],'observation':d['observation']}
                                 for d in self.decisions[-4:]],
                 'allowed_actions':[{k:x[k] for k in ('id','description','skill','tool','priority') if k in x}
                                    for x in options],
                 'skill_guidance':skill_guidance,
                 'background_knowledge':[{'id':part['id'],'title':part['title'],'heading':part['heading'],
                                          'text':part['text'],'source':part['source']}
                                         for part in self.inv.knowledge_hits],
                 'store_context':{key:self.inv.memory_context.get(key,[])[:2] for key in ('policies','facts','followups')},
                 'store_profile':self.inv.memory_context.get('profile'),
                 'prior_investigations':[{'id':row['id'],'title':row['title'],'scope':row['scope'],
                                          'status':row['status']}
                                         for row in self.inv.memory_context.get('experiences',[])[:2]]}
        model=self._model('attribution_step',context)
        proposed=(model.get('output') or {}).get('action_id')
        chosen=next((x for x in options if x['id']==proposed),None) if model.get('status')=='ok' else None
        source='validated_model' if chosen else 'rules'
        if not chosen:chosen=self._fallback(options)
        return chosen,{'status':model.get('status'),'model':model.get('model'),
                       'usage':model.get('usage'),'provider_request_id':model.get('provider_request_id'),
                       'selected_by':source,'proposed_action_id':proposed if isinstance(proposed,str) and len(proposed)<=100 else None,
                       'reason':action_reason(model,source)}

    def _execute(self, action):
        inv=self.inv;kind=action['kind']
        if kind=='finish':
            self.stop_reason='主要变动切片与优先线索已经核验，保留其余待查项'
            return {'status':'finished'}
        if kind=='close':
            self.closed.append(self.branch['row']['id']);self.branch=None
            return {'status':'branch_closed'}
        if action.get('skill'):inv.load(action['skill'],'当前轮允许的分析动作')
        if kind=='mechanism':
            event_id=action['event_id']
            result,node=inv.tool_step(action['tool'],'verification',self.root_id,{},action['description'],event_id=event_id)
            inv.mechanism_checks[event_id]={'event_id':event_id,'lane':action['lane'],
                                           'evidence_ref':inv.graph[-1]['evidence_ref'],'result':result}
            return self._observe(result)
        if kind=='specialist':
            tool=action['tool'];params=dict(action['params'])
            scope={}
            if tool=='get_funnel':
                channels=self.triage['dimensions'].get('channel',[])
                channel=inv.runner.analysis.filters.get('channel') or next(
                    (row['name'] for row in channels if row['name']!='店内收银'),None)
                if channel:
                    scope={'filters':{'channel':channel}}
                inv.cache['funnel_scope']=scope
            elif params.get('formula')=='online-orders-funnel-v1':
                scope=inv.cache.get('funnel_scope',{})
            if tool in ('get_funnel','get_ad_performance'):
                params['period']=inv.case['period']
            if tool=='get_ad_performance':
                for field in ('plan','creative'):
                    names=[r[0] for r in inv.runner.c.execute(f'SELECT DISTINCT {field} FROM ads')]
                    matches=[name for name in names if name in inv.case['question']]
                    if len(matches)==1:params[field]=matches[0]
            result,_=inv.tool_step(tool,'vertical' if tool=='decompose_metric' else 'verification',
                                   self.root_id,scope,action['description'],**params)
            self.done_tools.add(action['key'])
            if tool in ('get_funnel','get_ad_performance'):
                inv.cache['funnel' if tool=='get_funnel' else 'ads']=result
            if tool in ('get_launch_performance','get_promotion_review'):
                inv.cache[tool]=result
            return self._observe(result)
        if kind=='open':
            r=next(x for x in self.ranked if x['id']==action['branch_id'])
            result,node=inv.tool_step('split_metric_by_dimension','horizontal',self.root_id,{},
                                     '快速定位优先金额切片',dimension=r['dimension'])
            self.selected.append(r);self.branch={'row':r,'stage':'opened','node':node}
            return self._observe(result)
        branch=self.branch;r=branch['row'];scope={'filters':r['filters']}
        if kind=='decompose':
            result,node=inv.tool_step('decompose_metric','vertical',branch['node'],scope,
                                     '在当前切片内复算订单、每单实收与退款',formula='net-sales-three-factor-v1')
            branch['node']=node;branch['stage']='decomposed'
            components=result.get('components') or []
            branch['factor']=max(components,key=lambda x:abs(x['effect']))['factor'] if components else 'paid_orders_effect'
            return self._observe(result)
        if kind=='follow':
            result,node=inv.tool_step('split_metric_by_dimension','horizontal',branch['node'],scope,
                                     '沿主要金额因素继续定位',dimension=action['dimension'],
                                     metric=FOLLOW_METRIC[branch['factor']])
            if branch['factor']=='ticket_paid_effect':inv.graph[-1]['parent_relation']='investigation_link'
            branch['node']=node;branch['stage']='followed'
            if result.get('rows') and abs(result['rows'][0]['delta'])>=2500:
                branch['focused_scope']={'filters':result['rows'][0]['filters']}
            return self._observe(result)
        if kind=='refine':
            formula={'ticket_paid_effect':'ticket-items-price-v1',
                     'refund_effect':'refund-count-amount-v1'}.get(branch['factor'],'net-sales-three-factor-v1')
            result,node=inv.tool_step('decompose_metric','vertical',branch['node'],branch['focused_scope'],
                                     '锁定子切片后复核主因素的构成',formula=formula)
            branch['node']=node;branch['stage']='refined'
            return self._observe(result)
        if kind=='verify':
            focused=branch.get('focused_scope',scope)
            result,node=inv.tool_step('assess_hypothesis_evidence','verification',branch['node'],
                                     focused,'核对事件与切片的时间、对象和反证',events=self.events)
            inv.local_reviews.append({'scope':focused,'candidates':result.get('candidates',[]),
                                      'evidence_ref':inv.graph[-1]['evidence_ref']})
            branch['node']=node;branch['verified']=True
            return self._observe(result)
        if kind=='compare':
            alt=next(x for x in self.triage['dimensions'][r['dimension']] if x['name']!=r['name'])
            result,node=inv.tool_step('compare_control_slices','verification',branch['node'],scope,
                                     '比较同维度互斥参照切片',
                                     reference={'filters':{r['dimension']:alt['name']}})
            branch['node']=node;branch['compared']=True
            return self._observe(result)
        raise ValueError('未注册的归因行动')

    def run(self):
        if len(self.ranked)>1:self._shortlist()
        for number in range(1,MAX_ROUNDS+1):
            options=self._options()
            if not options:
                self.stop_reason='没有新的合法行动'
                break
            # Mandatory single-step transitions need no model call.
            if len(options)==1:
                action=options[0];decision={'status':'not_needed','selected_by':'mandatory','reason':'仅有一个合法下一步'}
            else:action,decision=self._choose(options,number)
            if action is None:
                self.stop_reason='无可执行行动'
                break
            graph_size=len(self.inv.graph)
            observation=self._execute(action)
            self.decisions.append({'round':number,'allowed_action_ids':[x['id'] for x in options],
                                   'action_id':action['id'],'kind':action['kind'],'decision':decision,
                                   'observation':observation,
                                   'evidence_ref':self.inv.graph[-1]['evidence_ref'] if len(self.inv.graph)>graph_size else None})
            if 'error' in observation and self.branch:
                self.branch=None
            if action['kind']=='finish':
                break
        else:self.stop_reason='达到归因循环轮数上限'
        if self.branch and self.branch['row']['id'] not in self.closed:
            self.stop_reason=self.stop_reason or '达到预算，当前路径保留待查'
        if not self.stop_reason:
            self.stop_reason='预算内优先分支已核对'
        selected_ids={r['id'] for r in self.selected}
        return {'selected':self.selected,'unexplored':[r for r in self.ranked if r['id'] not in selected_ids],
                'incomplete_branches':[r['id'] for r in self.selected if r['id'] not in self.closed],
                'pending_checks':[a['id'] for a in self._specialist_options()+self._mechanism_options()],
                'branch_limit':MAX_BRANCHES,'routing':self.route,'stop_reason':self.stop_reason,
                'loop_trace':self.decisions,'round_limit':MAX_ROUNDS,'model_call_limit':MAX_MODEL_CALLS}


def action_reason(model, source):
    reason=(model.get('output') or {}).get('reason')
    return reason[:160] if source=='validated_model' and isinstance(reason,str) else '按合法动作优先级选择'
