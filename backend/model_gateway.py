"""Model boundary. No credential, model SDK or fabricated model response is included."""
SLOTS={
 'intent':{'input':['question','known_scope','active_case'],'output':['period','filters','missing_field']},
 'planner':{'input':['scope','skill_catalog','evidence','remaining_budget'],'output':['tool','arguments','stop_reason']},
 'narrator':{'input':['verified_numbers','candidate_explanations','evidence_ids','actions'],'output':['facts','hypotheses','missing','suggestions']},
 'memory':{'input':['case_revisions','owner_facts','outcomes'],'output':['applicability','verification','expiry']}}
SLOTS['proactive_editor']={'input':['candidate_events','recent_deliveries','shop_context'],
                           'output':['selected_event_ids','rendered_title','rendered_body','question','suppression_reason']}

def invoke(slot,context):
    if slot not in SLOTS:raise ValueError('Unknown model slot')
    return {'status':'not_configured','slot':slot,'output':None}

def validate_model_output(output,evidence_ids,allowed_numbers):
    """接入模型后必须提供结构化引用；金额只能引用工具字段，不接受模型重算。"""
    if not isinstance(output,dict):raise ValueError('模型输出必须为对象')
    if set(output.get('evidence_ids',[]))-set(evidence_ids):raise ValueError('模型引用不存在的证据')
    if set(output.get('numeric_field_refs',[]))-set(allowed_numbers):raise ValueError('模型引用不存在的数值字段')
    return output

def plan_tools(context,runner,max_steps=6):
    """Optional bounded read-only tool loop. Replace invoke(), keeping this boundary."""
    from .tools import TOOL_CATALOG
    plan=[];seen=set()
    for step in range(max_steps):
        response=invoke('planner',{**context,'tool_catalog':TOOL_CATALOG,'tool_results':runner.trace,'remaining_budget':max_steps-step})
        if response.get('status')=='not_configured':return {**response,'steps':plan}
        out=response.get('output')
        if not isinstance(out,dict):return {'status':'invalid_output','steps':plan}
        if out.get('action')=='stop':return {'status':'completed','steps':plan,'reason':out.get('stop_reason')}
        tool=out.get('tool');args=out.get('arguments',{})
        if tool not in TOOL_CATALOG or not isinstance(args,dict):return {'status':'rejected_tool','steps':plan}
        import json
        key=tool+json.dumps(args,sort_keys=True)
        if key in seen:return {'status':'duplicate_call','steps':plan}
        seen.add(key)
        try:result=runner.call(tool,**args)
        except (ValueError,TypeError) as e:result={'error':str(e)}
        plan.append({'tool':tool,'arguments':args,'result':result})
    return {'status':'budget_exhausted','steps':plan}
