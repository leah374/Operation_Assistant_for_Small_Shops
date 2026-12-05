import json
from .db import ROOT

LEGACY_CATALOG=[
 {'name':'scope-quality','title':'口径与基线核验','types':[],'tools':['query_sales'],'checks':['确认门店、周期、渠道和销售额口径','先判断水位与基线，缺失不等于零'],'counter':'不完整交易窗不得输出经营主因','action':'等待来源恢复后重查同窗口'},
 {'name':'revenue-decomposition','title':'金额结构与量价拆解','types':[],'tools':['query_sales'],'checks':['先找金额变化集中的品类、商品、渠道、客群和时段','订单与每单净额采用两期均值分解；不能直接当作经营原因'],'counter':'不同维度和品类层级覆盖同一笔收入，不能相加','action':'先核对同向金额贡献最大的可操作单元'},
 {'name':'supply','title':'商品供给与替代','types':['stock_warning','supply','supply_clear'],'tools':['get_store_events','query_sales'],'checks':['核查停售或缺料起止时间与商品范围','比较受影响商品、未受影响商品与替代品'],'counter':'店主确认可售，或缺料发生在异动之后，应撤回供给解释','action':'确认实际可售与补料时间，恢复后观察受影响品类及替代品销售'},
 {'name':'acquisition-channel','title':'营业渠道与获客','types':['channel_pause','hours','traffic'],'tools':['get_store_events','get_funnel','query_sales'],'checks':['接单开关、营业变更先于异动','访问和转化必须在同渠道、同窗口、同去重口径下比较'],'counter':'访问埋点范围不一致时不能进行漏斗归因','action':'核查对应渠道接单设置；具备履约能力后恢复，并复查下一完整窗口'},
 {'name':'pricing-promotion','title':'价格与促销','types':['price','promotion'],'tools':['get_store_events','query_sales'],'checks':['核查实际到手价格、优惠承担方与生效范围','区分销售额增长、客单变化与利润变化'],'counter':'活动时间错开或未参加商品同幅变化时，应降低解释优先级','action':'复核优惠叠加与适用范围，比较活动组和非活动组，取得成本后再决定续投或续券'},
 {'name':'fulfillment-experience','title':'现场服务与顾客体验','types':['service','review','refund'],'tools':['get_store_events','query_sales'],'checks':['核查KDS覆盖、出杯时长、取消退款及原因','复购影响需要后续观察，不用当天差评直接推断当天全店损失'],'counter':'仅有少量差评，或时长样本缺失，无法确认整体体验原因','action':'优先处理已支付待制作订单和退款原因，记录峰值排队，复查下一窗口退款率'},
 {'name':'external-demand','title':'天气商圈与市场','types':['weather','peer','competitor','district','calendar','season','online','event','local','hotspot','consumption','audience'],'tools':['get_category_signals','query_sales'],'checks':['验证当期时间、地域、品类和客群覆盖','用渠道及冷热饮结构检验机制；同行只作外部参照'],'counter':'晚于异动的天气或竞品活动不能解释此前变化；全市数据不能替代本商圈','action':'核对到店与外卖变化，按已确认预订单分批备料，观察天气变化后客流恢复情况'},
 {'name':'advertising','title':'广告计划与素材核查','types':[],'tools':['get_ad_performance','query_sales'],'checks':['独立核对花费、计划、素材、售券归因窗口','有订单到核销映射后才讨论对门店销售额的影响'],'counter':'平台售券归因额不是门店收入，也不是因果增量','action':'核查计划投放状态、素材和归因延迟；取得核销映射前不据门店单小时涨跌直接增减预算'}]


LEGACY_NAMES = {
    'scope-quality':'scope-quality-baseline', 'revenue-decomposition':'revenue-factor-decomposition',
    'supply':'supply-substitution', 'acquisition-channel':'channel-acquisition',
    'pricing-promotion':'basket-price-mix', 'fulfillment-experience':'fulfillment-refund',
    'external-demand':'weather-calendar', 'advertising':'advertising-chain',
}

def _catalog():
    root = ROOT/'skills'
    descriptions = json.loads((root/'catalog.json').read_text(encoding='utf-8'))
    catalog = []
    for name, fields in descriptions.items():
        instructions = (root/name/'SKILL.md').read_text(encoding='utf-8')
        header = instructions.split('---', 2)[1]
        metadata = dict(line.split(': ', 1) for line in header.strip().splitlines())
        if metadata.get('name') != name or not metadata.get('description'):
            raise ValueError('无效的技能元数据: '+name)
        title = {
            'scope-quality-baseline':'口径与基线核验', 'quick-triage':'快速定位与路径规划',
            'horizontal-drilldown':'横向定位', 'revenue-factor-decomposition':'销售额因素拆解',
            'basket-price-mix':'件数、价格与组合', 'supply-substitution':'供给与替代',
            'channel-acquisition':'渠道与获客', 'fulfillment-refund':'履约、体验与退款',
            'weather-calendar':'天气和日历', 'hypothesis-validation':'假设与反证核验',
            'clarification-planning':'关键澄清', 'action-verification':'建议验证',
            'customer-retention':'客群与复购', 'advertising-chain':'广告链路',
            'district-competition':'商圈与竞品',
            'external-factors':'外部影响因素取证',
            'launch-review':'新品迭代与留存', 'promotion-review':'优惠活动效果与复盘'
        }[name]
        catalog.append({**metadata, **fields, 'title':title, 'version':1})
    return catalog


CATALOG = _catalog()


def install_skills():
    """Validate the packaged catalog. The service does not generate skill instructions at startup."""
    from .tools import TOOL_CATALOG
    for skill in CATALOG:
        if set(skill['tools']) - TOOL_CATALOG.keys():
            raise ValueError('技能引用未注册的工具: '+skill['name'])


def load_skill(name, version=1):
    canonical = LEGACY_NAMES.get(name, name)
    match = next((skill for skill in CATALOG if skill['name'] == canonical), None)
    if not match or match['version'] != version:
        raise ValueError('未知技能或版本')
    instructions = (ROOT/'skills'/canonical/'SKILL.md').read_text(encoding='utf-8')
    return {**match, 'instructions':instructions}
