import json
from .db import ROOT

CATALOG=[
 {'name':'scope-quality','title':'口径与基线核验','types':[],'tools':['query_sales'],'checks':['确认门店、周期、渠道和销售额口径','先判断水位与基线，缺失不等于零'],'counter':'不完整交易窗不得输出经营主因','action':'等待来源恢复后重查同窗口'},
 {'name':'revenue-decomposition','title':'金额结构与量价拆解','types':[],'tools':['query_sales'],'checks':['先找金额变化集中的品类、商品、渠道、客群和时段','订单与每单净额采用两期均值分解；不能直接当作经营原因'],'counter':'不同维度和品类层级覆盖同一笔收入，不能相加','action':'先核对同向金额贡献最大的可操作单元'},
 {'name':'supply','title':'商品供给与替代','types':['stock_warning','supply','supply_clear'],'tools':['get_store_events','query_sales'],'checks':['核查停售或缺料起止时间与商品范围','比较受影响商品、未受影响商品与替代品'],'counter':'店主确认可售，或缺料发生在异动之后，应撤回供给解释','action':'确认实际可售与补料时间，恢复后观察受影响品类及替代品销售'},
 {'name':'acquisition-channel','title':'营业渠道与获客','types':['channel_pause','hours','traffic'],'tools':['get_store_events','get_funnel','query_sales'],'checks':['接单开关、营业变更先于异动','访问和转化必须在同渠道、同窗口、同去重口径下比较'],'counter':'访问埋点范围不一致时不能进行漏斗归因','action':'核查对应渠道接单设置；具备履约能力后恢复，并复查下一完整窗口'},
 {'name':'pricing-promotion','title':'价格与促销','types':['price','promotion'],'tools':['get_store_events','query_sales'],'checks':['核查实际到手价格、优惠承担方与生效范围','区分销售额增长、客单变化与利润变化'],'counter':'活动时间错开或未参加商品同幅变化时，应降低解释优先级','action':'复核优惠叠加与适用范围，比较活动组和非活动组，取得成本后再决定续投或续券'},
 {'name':'fulfillment-experience','title':'现场服务与顾客体验','types':['service','review','refund'],'tools':['get_store_events','query_sales'],'checks':['核查KDS覆盖、出杯时长、取消退款及原因','复购影响需要后续观察，不用当天差评直接推断当天全店损失'],'counter':'仅有少量差评，或时长样本缺失，无法确认整体体验原因','action':'优先处理已支付待制作订单和退款原因，记录峰值排队，复查下一窗口退款率'},
 {'name':'external-demand','title':'天气商圈与市场','types':['weather','peer','competitor','district','calendar','season'],'tools':['get_category_signals','query_sales'],'checks':['验证当期时间、地域、品类和客群覆盖','用渠道及冷热饮结构检验机制；同行只作外部参照'],'counter':'晚于异动的天气或竞品活动不能解释此前变化；全市数据不能替代本商圈','action':'核对到店与外卖变化，按已确认预订单分批备料，观察天气变化后客流恢复情况'},
 {'name':'advertising','title':'广告计划与素材核查','types':[],'tools':['get_ad_performance','query_sales'],'checks':['独立核对花费、计划、素材、售券归因窗口','有订单到核销映射后才讨论对门店销售额的影响'],'counter':'平台售券归因额不是门店收入，也不是因果增量','action':'核查计划投放状态、素材和归因延迟；取得核销映射前不据门店单小时涨跌直接增减预算'}]

def install_skills():
    for s in CATALOG:
        path=ROOT/'skills'/s['name'];path.mkdir(parents=True,exist_ok=True)
        file=path/'SKILL.md'
        if not file.exists(): file.write_text('# '+s['title']+'\n\n适用：销售额涨跌调查。\n\n'+ '\n'.join(f'{i+1}. {x}' for i,x in enumerate(s['checks']))+'\n\n反证：'+s['counter']+'\n\n建议：'+s['action']+'\n\n工具：'+', '.join(s['tools'])+'\n\n停止：信息足以给出有条件建议，或关键证据不可得；保留疑点，不捏造损失金额。\n',encoding='utf-8')
    (ROOT/'skills'/'catalog.json').write_text(json.dumps(CATALOG,ensure_ascii=False,indent=2),encoding='utf-8')

def load_skill(name):
    s=next((s for s in CATALOG if s['name']==name),None)
    if not s:raise ValueError('未知技能')
    return {**s,'instructions':(ROOT/'skills'/name/'SKILL.md').read_text(encoding='utf-8')}
