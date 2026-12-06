"""External briefing feed over versioned public-information snapshots."""
import json
from datetime import date, timedelta

from .db import ROOT, SCENARIOS, TODAY, dump

PUBLIC_SCOPE = 'public-tsinghua'
CATEGORIES = {'hotspot':'近期热点','consumption':'消费趋势','audience':'人群趋势',
              'local':'周边动态','competitor':'竞品动态'}
GROUPS = {'weather':'local','calendar':'local','district':'local','season':'consumption',
          'peer':'consumption','competitor':'competitor'}
STATUS_LABELS = {'forecast':'预报','scheduled':'已公布','observed':'已观察','sample':'样本信号','unverified':'待核实'}
POLICY = {
    'hotspot': ('小批试内容或试饮，先看实际到店反馈，再考虑加原料。','相关关键词互动、到店顾客反馈与对应商品成交'),
    'consumption': ('用现有配方做一项小测试，保留常规款作为同期参照。','同档商品订单占比、客单与退款'),
    'audience': ('选合适时段和客群试一轮，保留原方案用于比较。','同时间段的新老客订单、到店与外卖结构'),
    'local': ('核对事件时间和门店距离，按实际进店和出杯能力安排岗位。','同期进店人次、到店订单和出杯时长'),
    'competitor': ('先核对竞品活动是否上线及其适用范围，再判断要不要响应。','相同价位和时段的本店到店订单、优惠使用及退款'),
}


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS case_external_refs(
        case_id TEXT PRIMARY KEY REFERENCES cases(id), source_id TEXT NOT NULL, snapshot TEXT NOT NULL)""")
    if c.execute("SELECT 1 FROM settings WHERE key='wind_feed_v1'").fetchone():
        return
    base = date.fromisoformat(TODAY)
    region = c.execute("SELECT region FROM store_profiles WHERE store_id='tea_001'").fetchone()[0]
    # Each published fixture has its own validity window, sampling limits and reusable evidence ID.
    fixtures = [
        ('roast', 'hotspot', -4, 3, 480, 1320, 'sample', 2,
         '烘烤风味进入近期茶饮讨论', '样本中关于烤奶、焙茶的讨论增多，内容多集中在午后与冬季热饮场景。',
         '茶饮内容趋势样本', '近7天样本帖与互动，覆盖多个地区', '内容热度容易受推荐流量影响，样本无本店成交数据。',
         '先用现有焙火茶底做热饮试饮或一条内容，按实际点单反馈决定是否上新。'),
        ('warm', 'consumption', -3, 4, 480, 1320, 'sample', 3,
         '午后热饮需求值得关注', '周边茶饮观察样本中，热饮与轻乳搭配更常见，午后比上午集中。',
         '商圈同类菜单与产品观察', '大学城步行圈的公开菜单与展示样本，近7天汇总', '没有竞品实际销量，展示频率不能替代成交占比。',
         '下午先保留一款热轻乳茶现货，按冷热饮订单比例小批补料。'),
        ('budget', 'consumption', -11, 1, 480, 1320, 'sample', 1,
         '学生客群关注低门槛单杯优惠', '较早一轮菜单观察中，学生餐饮套餐常强调单人预算与可叠加价。',
         '餐饮菜单观察', '商圈抽样菜单，较早一轮采集', '仅观察标价和套餐，未覆盖实际券使用率。',
         '如要促销，先测一款单杯券，同时保留无活动时段对照。'),
        ('school', 'audience', 0, 2, 960, 1200, 'scheduled', 3,
         '学生下课后人流可能更集中', '据样例课程安排，教学区下午课程在16:20–17:10集中结束。',
         '园区公开课表', '大学城教学区，覆盖下午常规课程', '课表只能推定出行时间，实际经过门店和进店量待观察。',
         '16:00 前确认自提区秩序，观察16:20后的进店量再补日常原料。'),
        ('commute', 'audience', -2, 2, 1020, 1200, 'sample', 2,
         '晚间自提关注取餐速度', '附近写字楼下班时段的公开留言里，预约和免排队取餐反复出现。',
         '周边公开留言样本', '写字楼周边，工作日傍晚观察样本', '主动留言可能偏向高关注用户，不能推断全体顾客偏好。',
         '高峰前检查自提指引和取餐码，观察订单完成时长再决定是否增加备单。'),
        ('market', 'local', 1, 1, 1020, 1200, 'scheduled', 5,
         '园区社团市集明晚开场', '园区公告显示17:00–20:00安排社团市集，入口距样例门店约400米。',
         '园区主办方公告', '大学城园区东广场，公告已发布', '公告能确认安排，实际到场和经过门店的人流未知。',
         '明天下午提早核对茶底和杯材，按进店量分批备料并预留一个自提岗位。'),
        ('access', 'local', 0, 1, 960, 1080, 'scheduled', 4,
         '东门通道下午分段维护', '物业样例通知称16:00–18:00东门分段维护，行人可经北门绕行。',
         '园区物业通知', '大学城东门及替代步行路线', '影响范围为该入口，不能直接推断整店客流下滑。',
         '在自提说明里更新绕行指引，16:00 后核对到店客流，避免提前追加投流。'),
        ('peer-coupon', 'competitor', 0, 0, 1080, 1320, 'scheduled', 4,
         '附近茶饮店晚间上线双杯券', '竞品样例公开菜单公布18:00起双杯券，仅适用指定规格。',
         '竞品公开活动页', '大学城步行圈，已公开的上架预告', '优惠开始前的销售变化不能归因于该活动；未知竞品实际核销量。',
         '先对比规格和可用时段，等18:00后观察本店同价位商品，再决定是否调整福利。'),
        ('peer-drink', 'competitor', -1, 4, 480, 1320, 'unverified', 2,
         '周边店铺出现低糖轻乳试卖海报', '样例海报显示有一款低糖轻乳饮品可能进入试卖，仍需核实售价及可售门店。',
         '商圈公开海报样本', '大学城周边两条公开店面观察', '尚未确认多店参加，也没有持续供应或销量信息。',
         '先核实试卖及实际价格，保留本店已有低糖选项并记录相关顾客反馈。'),
        ('late-note', 'local', 0, 0, 1110, 1260, 'scheduled', 5,
         '晚间校园活动新增北门散场动线', '园区下午临时公告说明晚间活动结束后从北门分流。',
         '园区临时公告', '大学城北门周边，临时发布', '临时安排只在公告发布后可见，实际散场人数待确认。',
         '若晚间有经营安排，先核对临近时点的客流和自提动线。'),
    ]
    for scenario in SCENARIOS:
        for key, kind, start_offset, end_offset, starts, ends, status, priority, title, fact, source, coverage, limits, action in fixtures:
            start_day = base+timedelta(days=start_offset)
            until = base+timedelta(days=end_offset)
            # Published before decision, except a deliberate late-release example.
            publication = base if start_offset>=0 else start_day
            at = '15:45' if key=='late-note' else '09:00'
            publish = f'{publication.isoformat()}T{at}:00+08:00'
            payload = {'title':title,'fact':fact,'until_day':until.isoformat(),'feed_status':status,
                       'sample_scope':coverage,'limits':limits,'advice':action,'priority':priority}
            c.execute('INSERT OR IGNORE INTO external_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      (f'wind:{scenario}:{key}',scenario,kind,start_day.isoformat(),region,starts,ends,
                       publish,publish,'simulated_feed','ok','模拟'+source,None,dump(payload)))
    c.execute("INSERT INTO settings VALUES('wind_feed_v1','true')")


def _snapshot(row):
    data = json.loads(row['payload'])
    kind = GROUPS.get(row['kind'],row['kind'])
    if kind not in CATEGORIES or ('feed_status' not in data and row['kind']=='calendar'):
        return None
    if row['kind']=='competitor' and 'feed_status' not in data and row['verification']=='unverified':
        return None
    if row['kind']=='weather' and data.get('rain_probability',0)<.6:
        return None
    default_status = 'forecast' if row['kind']=='weather' else 'unverified' if row['verification']=='unverified' else 'scheduled'
    action, check = POLICY[kind]
    status = data.get('feed_status',default_status)
    return {'id':row['id'],'kind':kind,'source_kind':row['kind'],'title':data.get('title',data['fact']),
            'fact':data['fact'],'status':status,'status_label':STATUS_LABELS[status],
            'source':row['source_name'],'source_url':row['source_url'],'region':row['region'],
            'published_at':row['published_at'],'available_at':row['fetched_at'],
            'day':row['target_day'],'until_day':data.get('until_day',row['target_day']),
            'start':row['starts'],'end':row['ends'],'advice':data.get('advice',action),'check':check,
            'sample_scope':data.get('sample_scope',row['region']+'可见计划或预测窗口'),
            'limits':data.get('limits','事前信息只作经营提示，实际到店与交易需要当期数据核验。'),
            'priority':data.get('priority',3)}


def _observed_signals(c, scenario, lower, minute, region):
    items = []
    for row in c.execute("""SELECT * FROM signals WHERE scenario=? AND day>=? AND day<=?
        AND (available_day<? OR (available_day=? AND available_minute<=?))
        AND type IN ('weather','peer') AND status='confirmed'""",(scenario,lower,TODAY,TODAY,TODAY,minute)):
        data = json.loads(row['payload'])
        kind = GROUPS[row['type']]
        action,check = POLICY[kind]
        available = row['available_minute']
        known = f"{row['available_day']}T{available//60:02d}:{available%60:02d}:00+08:00"
        coverage = f"同商圈 {data['sample']} 家模拟样本" if data.get('sample') else '模拟逐小时本地观测'
        items.append({'id':row['id'],'kind':kind,'source_kind':row['type'],'title':data['fact'],
                      'fact':data['fact'],'status':'sample' if row['type']=='peer' else 'observed',
                      'status_label':'样本信号' if row['type']=='peer' else '已观察',
                      'source':row['source'],'source_url':None,'region':data.get('region',region),
                      'published_at':known,'available_at':known,'day':row['day'],'until_day':row['day'],
                      'start':row['start_minute'],'end':row['end_minute'],'advice':action,'check':check,
                      'sample_scope':coverage,'limits':'同商圈观察只作参照，仍须核对本店范围及时段。',
                      'priority':4})
    return items


WIND_DAY_RANGES = (3,7,14,30,60,90)


def briefing(c, scenario, minute, days=7):
    if days not in WIND_DAY_RANGES:
        raise ValueError('请选择最近 3、7、14、30、60 或 90 天')
    day = date.fromisoformat(TODAY)
    lower = (day-timedelta(days=days-1)).isoformat()
    upper = (day+timedelta(days=7)).isoformat()
    as_of = f'{TODAY}T{minute//60:02d}:{minute%60:02d}:00+08:00'
    region = c.execute("SELECT region FROM store_profiles WHERE store_id='tea_001'").fetchone()[0]
    raw = c.execute("""SELECT * FROM external_snapshots WHERE scenario=? AND target_day>=? AND target_day<=?
        AND published_at>=? AND published_at<=? AND fetched_at<=? AND quality='ok' ORDER BY published_at DESC,id""",
                    (scenario,lower,upper,lower,as_of,as_of)).fetchall()
    # Consolidate repeated versions and repetitive weather forecasts for a usable stream.
    items = []
    seen = set()
    for row in raw:
        item = _snapshot(row)
        if item is None or (row['kind']=='weather' and item['day']!=TODAY):
            continue
        key = (item['day'],item['start'],item['kind'],item['title'])
        if key not in seen:
            items.append(item)
            seen.add(key)
    items.extend(_observed_signals(c,scenario,lower,minute,region))
    for item in items:
        start = (item['day'],item['start'])
        finish = (item['until_day'],item['end'])
        item['phase'] = 'upcoming' if start>(TODAY,minute) else 'past' if finish<=(TODAY,minute) else 'active'
    items.sort(key=lambda row:(row['phase']!='past',row['priority'],row['published_at'],row['id']),reverse=True)
    return {'status':'ok','scenario':scenario,'as_of':minute,'day':TODAY,
            'items':items,'categories':CATEGORIES,'days':days,'region':region,'mode':'simulated',
            'featured_id':next((row['id'] for row in items if row['phase']!='past' and row['priority']>=4),None)}


def find_item(c, scenario, minute, item_id):
    result = briefing(c,scenario,minute,days=max(WIND_DAY_RANGES))
    return next((item for item in result['items'] if item['id']==item_id),None)


def public_briefing(days=30, *, display_day=None):
    """Read the verified snapshot separately from scenario and replay data."""
    if days not in WIND_DAY_RANGES:
        raise ValueError('请选择最近 3、7、14、30、60 或 90 天')
    snapshot=json.loads((ROOT/'data'/'tsinghua_public.json').read_text(encoding='utf-8-sig'))
    checked=snapshot['checked_on']
    day=display_day or checked
    lower=(date.fromisoformat(day)-timedelta(days=days-1)).isoformat()
    items=[]
    for source in snapshot['items']:
        published=source.get('published_at') or checked
        relevant=source['status']=='scheduled' and source['day']>=day
        if published>checked or (published<lower and not relevant and not source.get('reference')):
            continue
        item={**source,'origin':'public','available_at':checked,'until_day':source['day'],
              'phase':'upcoming' if relevant else 'reference' if source.get('reference') else 'past'}
        items.append(item)
    items.sort(key=lambda row:(not row.get('reference',False),row['priority'],
                               row.get('published_at') or checked),reverse=True)
    return {'status':'ok','items':items,'categories':{**CATEGORIES,'supply':'供应链'},
            'mode':'public','day':day,'days':days,'region':'北京 · 清华园',
            'shop':snapshot['shop'],'checked_on':checked,
            'featured_id':next((row['id'] for row in items if row['phase']=='upcoming'),None)}


def find_public_item(item_id):
    return next((item for item in public_briefing(max(WIND_DAY_RANGES))['items'] if item['id']==item_id),None)


def case_evidence(c, case_id, source_id):
    row = c.execute('SELECT snapshot FROM case_external_refs WHERE case_id=? AND source_id=?',
                    (case_id,source_id)).fetchone()
    return json.loads(row[0]) if row else None


def relevance(item, window, as_of):
    """Compare the source window with sales coverage, without inferring causation."""
    last = window['current'][-1]
    overlap = any(item['day']<=day<=item['until_day'] and
                  max(window['start'],item['start'])<min(
                      window['end'] if day==last else 1320,item['end'])
                  for day in window['current'])
    future = (item['day'],item['start'])>(TODAY,as_of)
    if future:
        statement = '该信息的适用时段尚未开始，可用于准备，不能解释此前销售变化。'
    elif not overlap:
        statement = '信息适用范围与本次销售观察窗口不重叠。'
    elif item['status'] in ('forecast','scheduled','unverified'):
        statement = '来源是预报、排期或待核实信号，需先核验实际发生情况。'
    else:
        statement = '该外部信号可作同期参照，需核对本店渠道、客流和可售情况。'
    return {'overlap':overlap,'future':future,'statement':statement}
