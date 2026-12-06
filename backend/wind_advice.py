"""Planning handlers for the wind workspace, separate from the chat router."""
import json
import re

from .db import setting
from .external_feed import PUBLIC_SCOPE
from .tools import ToolRunner
from . import tasking, wind_preferences


TOPICS = {
    'new_product': {
        'title':'新品设计','skill':'launch-review','tool':'review_launch_reference',
        'aliases':('新品设计','设计新品','开发新品','试做新品','研发新品','上什么新品'),
        'sources':('public:winter-tea-nov','public:luckin-yunnan-nov23'),
        'intro':'先做一款现有原料能支持的小样，把下一次采购留到验证之后。',
        'actions':[
            '选现有高销量饮品做底，试一项变化（甜度、口味或冷热），记录配方、单杯成本和备料量。',
            '工作日、周末各挑一个可比时段小批量上架，记录售出、退款、剩料和制作耗时；用同价位旧品作参照。',
            '若品类净销售额有改善、毛利和出杯稳定，再扩大供应。若只挤占旧品，先缩量或改配方。'],
        'question':'你更想测试口味、减少原料积压，还是提高下午时段的销售额？'
    },
    'competitor': {
        'title':'竞品应对','skill':'district-competition','tool':'compare_competitor_signals',
        'aliases':('竞品应对','应对竞品','应对竞争','隔壁抢','隔壁降价','竞品动作'),
        'sources':('public:nearby-chagee','public:chagee-nishuihan-dec4','public:luckin-yunnan-nov23'),
        'intro':'周边门店可以查客源是否重叠。头部品牌的上新或联名，可用来选一个本店能低成本试验的做法。',
        'actions':[
            '核对周边活动的实际门店、渠道、到手价和起止时间；用同周几同一时段的进店量、成交率和净销售额查重叠。',
            '看头部品牌动作中的风味、产品表达或活动玩法，先确认本店原料、定价和出杯能否支持。',
            '挑一个变量做小范围试验，例如只改菜单上的茶底描述，比较两个可比时段的点单率、净额和出杯时间。'],
        'question':'你想先看周边是否分流，还是从头部品牌上新里找一个可以试的做法？'
    },
    'promotion': {
        'title':'优惠活动设计','skill':'promotion-review','tool':'estimate_offer_budget',
        'aliases':('优惠活动设计','做个活动','设计优惠','下一轮优惠','下次活动','设计活动','优惠方案'),
        'sources':('public:kunqu-dec6','public:catering-oct'),
        'intro':'先定一个活动目标和预算，再决定发什么券。建议从一款单品、一个时段做起。',
        'actions':[
            '把目标写成可复核的指标，选定目标时段和商品。设折扣上限、券量上限和原料下限。',
            '对照同周几、同渠道、未做同类促销的时段，同时记下客流、核销、退款及原价订单变化。',
            '结束后同时看覆盖商品和全店净销售额，以及实收减原料和包装后的贡献；达到预算上限就暂停发券。'],
        'question':'这次更需要带新客、增加非高峰订单，还是处理余料？'
    },
    'supplier': {
        'title':'供应商比选','skill':'supply-substitution','tool':'compare_supplier_quotes',
        'aliases':('供应商比选','选供应商','找供应商','换供应商','对比供应商','比价'),
        'sources':('public:milk-nov3','public:packaging-landscape'),
        'intro':'先把同规格到店成本、起订量和应急交期放到一张表，再决定要不要试单。',
        'actions':[
            '向候选方索取当期书面报价、产品规格、资质及合规资料，核对含税运费、退补条件及保质期。',
            '用小单做试料或密封、适配测试，按可实际使用的单位核算到店成本，同时记录到货稳定性。',
            '保留原供货作为对照。替代品通过门店测试后，再设最低库存和触发补货的交期。'],
        'question':'你优先比较哪一种原料或包材？大概每周用多少？'
    }
}


def topic_for(text):
    return next((key for key,value in TOPICS.items()
                 if any(alias in text for alias in value['aliases'])),None)


def source_intent(text,active):
    if re.search(r'(关注|订阅|添加|配置|管理|移除|取消关注).{0,12}(来源|信息源|网页|网站|RSS|https?://)',text,re.I):
        return True
    if (re.search(r'(关注|订阅|添加|配置|取消关注|移除)',text) and '://' in text
            or re.search(r'^(我的|有哪些|列出|查看).{0,6}(来源|信息源)',text)
            or text.rstrip('。？?！!') in ('帮我关注','我想订阅','订阅','关注来源')):
        return True
    return bool(active and active['kind']=='wind_sources' and text.strip().startswith(('https://','http://')))


def source_result(c,text,pending_action):
    remove=(any(word in text for word in ('取消关注','移除','取消订阅')) or
            pending_action=='remove' and text.strip().startswith(('https://','http://')))
    rows=wind_preferences.sources(c)
    url=re.search(r'https?://[^\s<>“”"。，、；！）】]+',text)
    if url:
        clean=wind_preferences.clean_url(url[0].rstrip('.,;)'))
        if remove:
            row=next((row for row in rows if row['url']==clean),None)
            if row:
                wind_preferences.edit_source(c,{'action':'remove','id':row['id']})
            return ('已取消关注，收藏中的条目会保留。' if row else '这个网页当前未被关注。',{},[])
        row=wind_preferences.add_source(c,clean)
        return ('已关注 '+row['name']+'。首次读取完成后，可在经营风向里看到可用条目。',
                {'source':row},[])
    if remove:
        row=next((row for row in rows if row['name'] in text),None)
        if row:
            wind_preferences.edit_source(c,{'action':'remove','id':row['id']})
            return ('已取消关注 '+row['name']+'，收藏中的条目会保留。',{},[])
    if remove:
        return ('请发给我要取消关注的网页地址，或在「关注来源」里找到它。',{'needs_url':True,'pending_action':'remove'},[])
    if any(word in text for word in ('列出','管理','已关注','我的','哪些','查看')):
        names='、'.join(row['name'] for row in rows)
        answer=('目前关注了 '+names+'。' if rows else '你还没有关注额外来源。')
        return (answer+'可以在「关注来源」中管理，也可以把网页或 RSS 地址发给我。',{},[])
    return ('把你想关注的公开 HTTPS 网页或 RSS 地址发给我。我会保存到「关注来源」，并在读取后把可用条目放进信息流。',
            {'needs_url':True},[])


def _discussion(topic,text,notes):
    context=' '.join([*notes,text])
    if '不降价' in context or '不打折' in context or '不想降价' in context:
        if topic=='competitor':
            return '按不降价来做，先试招牌陈列和预点单取餐，比较高峰成交率、取餐等待与毛利。'
        if topic=='promotion':
            return '按不打折来做，可以测试预点单便利或更清楚的套餐陈列，保持原价与商品范围一致。'
    if topic=='new_product':
        base=next((word for word in ('乌龙','茉莉','红茶','绿茶') if word in context),'')
        if base:
            return f'可以用现有{base}茶底做低甜版本的小样，沿用现有配料和杯型。第一轮与原甜度对比，记录盲试偏好、出杯时间和原料用量。'
        if '热饮' in context or '冬天' in context:
            return '可先用现有茶底做热饮样品，比较放置后风味、出杯时长和高峰备料压力。'
        if any(word in context for word in ('茶底','现有原料','不买原料')):
            return '优先复用你提到的现有茶底和辅料。第一轮只改甜度或冷热其中一项，并让旧款保持原配方。'
    if topic=='competitor' and any(word in context for word in ('降价','折扣','优惠券','第二杯')):
        return '先核对对方优惠后的实际到手价和限用时段。仅在客流重叠时段跟踪自店同价位商品的成交率和净销售额，再判断是否需要调整。'
    if topic=='supplier' and any(word in context for word in ('奶','杯','吸管','包材','茶叶','果酱')):
        return '先按你提到的品类统一规格与验收标准，再把可用单位成本和交期放在一起比较。'
    budget=re.search(r'(?:预算|上限)[约为是：:\s]*(\d{1,6})\s*元',context)
    if topic=='promotion' and budget:
        return f'先把让利预算封顶在 {budget[1]} 元，根据每笔补贴反推券量，并记录最终实收。'
    return ''


def advice(c,scenario,topic,text,notes):
    config=TOPICS[topic]
    runner=ToolRunner(c,scenario,int(setting(c,'minute')))
    skill=runner.call('load_skill',name=config['skill'],version=1)
    if 'instructions' not in skill:
        raise ValueError('经营建议技能暂不可用')
    evidence=[]
    if scenario==PUBLIC_SCOPE:
        for source_id in config['sources']:
            item=runner.call('get_external_evidence',source_id=source_id).get('item')
            if item:
                evidence.append({key:item[key] for key in ('id','title','source_url','limits')})
    planning=runner.call(config['tool'],question=' '.join([*reversed(notes),text]),sources=evidence)
    personalized=_discussion(topic,text,notes)
    answer=personalized or config['intro']
    question=config['question']
    if personalized:
        question={'new_product':'你希望把哪一款现有饮品当作本次的对照款？',
                  'competitor':'你目前更容易改善陈列、出杯，还是预点单取餐？',
                  'promotion':'你想优先选哪一款商品、哪个时段来试？',
                  'supplier':'你有当前到店单价、起订量或候选报价可以一起比较吗？'}[topic]
    data={'topic':topic,'title':config['title'],'skill':skill['title'],'skill_id':skill['name'],
          'actions':config['actions'],'evidence':evidence,'question':question,
          'planning':planning,'planning_tool':config['tool']}
    return answer,data,runner.trace


def handle(c,thread,scenario,command,text,topic,current,shortcut_title=None):
    from .chat import append,read_thread
    if command=='wind_advice' and (not isinstance(topic,str) or topic not in TOPICS):
        raise ValueError('请选择要讨论的经营建议')
    kind=command
    same=bool(current and current['kind']==kind and
              (kind=='wind_sources' or not shortcut_title and current['source_id']==topic))
    if kind=='wind_advice':
        # Keep recent owner details from this planning task for subsequent turns.
        notes=[row[0] for row in c.execute("""SELECT text FROM messages WHERE conversation_id=? AND role='user'
             AND json_extract(payload,'$.task_id')=? ORDER BY rowid DESC LIMIT 4""",(thread,current['id']))] if same else []
        answer,result,trace=advice(c,scenario,topic,text,notes)
        if shortcut_title or same:
            result['title']=shortcut_title or current['subject']
        source_refs=[item['id'] for item in result['evidence']]
    else:
        pending=None
        if same:
            row=c.execute("""SELECT json_extract(payload,'$.result.data.pending_action')
                FROM messages WHERE conversation_id=? AND role='assistant'
                AND json_extract(payload,'$.task_id')=? ORDER BY rowid DESC LIMIT 1""",
                (thread,current['id'])).fetchone()
            pending=row[0] if row else None
        answer,result,trace=source_result(c,text,pending)
        source_refs=[result['source']['id']] if result.get('source') else []
    task_id=current['id'] if same else tasking.create(c,thread,scenario,kind,
            result.get('title','关注来源'),source_id=topic)
    append(c,thread,'user','text',text or TOPICS[topic]['title'],{'task_id':task_id})
    tasking.update(c,task_id,status='awaiting_input' if result.get('question') or result.get('needs_url') else 'completed')
    tasking.event(c,task_id,'wind_result',{'skill':result.get('skill_id'),'source_refs':source_refs,'same_task':same})
    append(c,thread,'assistant','fact_query',answer,{'task_id':task_id,'result':{
        'status':'ok','query_spec':{'metric':kind,'period':'today','filters':{}},
        'data':result,'source_refs':source_refs,'trace':trace}})
    return read_thread(c,thread)
