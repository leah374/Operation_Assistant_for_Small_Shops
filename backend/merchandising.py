"""Launch and promotion evidence for the simulated single-store replay."""
from collections import defaultdict
from datetime import date, timedelta
from statistics import mean, median

from .db import SCENARIOS, TODAY
from .tools import DRINK_CATEGORIES, ledger, scope

TODAY_DATE = date.fromisoformat(TODAY)
OPEN, CLOSE = 480, 1320
LAUNCH_SKUS = (
    ('p13', '桂花燕麦轻乳', 'p03', 'p04', 15, 590, 3, 4),
    ('p14', '芒果椰乳冰', 'p07', 'p08', 8, 1000, 1, 4),
)


def review_topics(question):
    topics = []
    if any(word in question for word in ('新品','上新','试卖','常驻','留住','值得留','值得保留','留下','开发新')):
        topics.append('launch-review')
    if any(word in question for word in ('优惠活动','促销','做活动','双杯优惠','立减','活动效果','活动有效','活动是否','复盘活动','活动达标')):
        topics.append('promotion-review')
    return topics


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS product_launches(
        product_id TEXT PRIMARY KEY REFERENCES products(id), launch_day TEXT NOT NULL,
        peer_id TEXT NOT NULL REFERENCES products(id), ingredient_cost_fen INTEGER NOT NULL,
        source_product_id TEXT REFERENCES products(id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS historical_launches(
        product_id TEXT PRIMARY KEY REFERENCES products(id), launch_day TEXT NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS offer_runs(
        id TEXT PRIMARY KEY, scenario TEXT NOT NULL, day TEXT NOT NULL, name TEXT NOT NULL,
        starts INTEGER NOT NULL, ends INTEGER NOT NULL, category TEXT NOT NULL, channel TEXT NOT NULL,
        goal_orders INTEGER NOT NULL, goal_net_fen INTEGER NOT NULL, known_minute INTEGER NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS offer_lines(
        line_id TEXT PRIMARY KEY REFERENCES lines(id), offer_id TEXT NOT NULL REFERENCES offer_runs(id),
        merchant_discount_fen INTEGER NOT NULL CHECK(merchant_discount_fen>=0))""")
    c.execute('CREATE INDEX IF NOT EXISTS ix_offer_lines_offer ON offer_lines(offer_id)')
    if c.execute("SELECT 1 FROM settings WHERE key='launch_offer_fixture_v1'").fetchone():
        _seed_historical_launches(c)
        return
    for pid, name, original, peer, age, cost, numerator, denominator in LAUNCH_SKUS:
        launched = (TODAY_DATE-timedelta(days=age-1)).isoformat()
        src = c.execute('SELECT * FROM products WHERE id=?',(original,)).fetchone()
        c.execute('INSERT OR IGNORE INTO products VALUES(?,?,?,?,?,?)',
                  (pid,name,src['category1'],src['category2'],src['price'],src['ingredient']))
        c.execute("""INSERT OR IGNORE INTO recipe_ingredients
            SELECT ?,ingredient,amount,unit FROM recipe_ingredients WHERE product_id=?""",(pid,original))
        c.execute('INSERT OR IGNORE INTO product_launches VALUES(?,?,?,?,?)',(pid,launched,peer,cost,original))
        # Reassign some simulated flavor variants at launch. Paid amounts, refunds and order totals stay intact.
        lines = c.execute("""SELECT l.id,o.id AS order_id FROM lines l JOIN orders o ON o.id=l.order_id
                              WHERE l.product_id=? AND o.day>=?""",(original,launched)).fetchall()
        reassigned = [(pid,row['id']) for row in lines
                      if int(row['order_id'].rsplit(':',1)[1])%denominator<numerator]
        c.executemany('UPDATE lines SET product_id=? WHERE id=?',reassigned)

    past = [(TODAY_DATE-timedelta(days=i)).isoformat() for i in (17,10,3)]
    batches = [('base',day,'午后双杯优惠',720,1020,'茶乳饮品','店内收银',5,12500,480)
               for day in past]
    for sc in SCENARIOS:
        if sc in ('promotion','price'):
            batches.append((sc,TODAY,'午后双杯优惠',720,1020,'茶乳饮品','店内收银',18,48000,480))
        else:
            batches.append((sc,TODAY,'午后茶饮立减',720,1020,'茶乳饮品','店内收银',5,13000,480))
    for sc, day, name, start, end, cat, ch, orders, goal_fen, known in batches:
        offer_id = f'offer:{sc}:{day}'
        c.execute('INSERT OR IGNORE INTO offer_runs VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                  (offer_id,sc,day,name,start,end,cat,ch,orders,goal_fen,known))
        # Simulated benefit links mark the actually discounted eligible lines.
        c.execute("""INSERT OR IGNORE INTO offer_lines
            SELECT l.id,?,p.price*l.qty-l.paid FROM lines l
            JOIN orders o ON o.id=l.order_id JOIN products p ON p.id=l.product_id
            WHERE o.scenario=? AND o.day=? AND o.minute>=? AND o.minute<?
              AND p.category1=? AND o.channel=? AND o.discount>0 AND p.price*l.qty>l.paid""",
                  (offer_id,sc,day,start,end,cat,ch))
    c.execute("INSERT INTO settings VALUES('launch_offer_fixture_v1','true')")
    _seed_historical_launches(c)


def _seed_historical_launches(c):
    # The replay uses first recorded sales as simulated launch dates for archived products.
    c.execute("""INSERT OR IGNORE INTO historical_launches
        SELECT p.id,min(o.day) FROM products p
        JOIN lines l ON l.product_id=p.id JOIN orders o ON o.id=l.order_id
        WHERE o.shop='tea_001' AND o.scenario='base' AND o.status='confirmed'
          AND NOT EXISTS (SELECT 1 FROM product_launches WHERE product_id=p.id)
          AND NOT EXISTS (SELECT 1 FROM historical_launches WHERE product_id=p.id)
          AND EXISTS (SELECT 1 FROM product_launches pl JOIN products current ON current.id=pl.product_id
                      WHERE current.category1=p.category1 AND current.category2=p.category2)
        GROUP BY p.id""")


def _day(value):
    return date.fromisoformat(value)


def launch_breaks(c, baseline_days):
    if not baseline_days:
        return set()
    return {name for row in c.execute("""SELECT p.name,s.name FROM product_launches x
        JOIN products p ON p.id=x.product_id JOIN products s ON s.id=x.source_product_id
        WHERE x.launch_day>? AND x.launch_day<=?""",(min(baseline_days),TODAY)) for name in row}


def _money_rows(rows):
    return {'net_fen':sum(r['net'] for r in rows), 'paid_fen':sum(r['line_paid'] for r in rows),
            'refund_fen':sum(r['refund'] for r in rows), 'units':sum(r['qty'] for r in rows),
            'orders':len({r['id'] for r in rows})}


def _scope_rows(rows, filters):
    return [row for row in rows if all(row.get(k)==v for k,v in filters.items())]


def _launches(c):
    return c.execute("""SELECT x.*,p.name,p.category1,p.category2,peer.name AS peer_name FROM product_launches x
        JOIN products p ON p.id=x.product_id JOIN products peer ON peer.id=x.peer_id ORDER BY x.launch_day""").fetchall()


def _repeat_orders(c, rows):
    order_ids = {row['id'] for row in rows}
    buyers = defaultdict(int)
    for order_id in order_ids:
        match = c.execute('SELECT customer_id FROM analysis_customer_ids WHERE order_id=?',(order_id,)).fetchone()
        if match is not None:
            buyers[match['customer_id']]+=1
    return {'linked_orders':sum(buyers.values()),'identified_buyers':len(buyers),
            'repeat_buyers':sum(count>1 for count in buyers.values())}


def launched_products(c, scenario, period, minute, rows=None, filters=None):
    filters = {k:v for k,v in (filters or {}).items() if v and v!='全部'}
    window = scope(period,minute)
    days = window['current']
    watermark = min(825,minute) if scenario=='stale' and TODAY in days else minute
    actual = rows if rows is not None else ledger(c,scenario,days,window['start'],window['end'],watermark,period)
    actual = _scope_rows(actual,filters)
    by_product = defaultdict(list)
    for row in actual:
        by_product[row['product_id']].append(row)
    launches = []
    live = period in ('today','hour')
    for raw in _launches(c):
        p = dict(raw)
        if p['launch_day']>days[-1] or any(filters.get(key,p[key])!=p[key] for key in ('category1','category2')) or filters.get('product',p['name'])!=p['name']:
            continue
        qualified_days = [day for day in days if day>=p['launch_day']]
        own = by_product[p['product_id']]
        stats = _money_rows(own)
        age = (_day(days[-1])-_day(p['launch_day'])).days+1
        trend = []
        if live:
            for start in range(window['start']//60*60,min(window['end'],watermark),60):
                lines = [r for r in own if start<=r['minute']<start+60]
                trend.append({'at':start,'net_fen':sum(r['net'] for r in lines),
                              'units':sum(r['qty'] for r in lines)})
        else:
            for day in qualified_days:
                trend.append({'day':day,'net_fen':sum(r['net'] for r in own if r['day']==day)})
        category_net = sum(r['net'] for r in actual if r['day'] in qualified_days and r['category1']==p['category1'])
        peer_filters = {k:v for k,v in filters.items() if k!='product'}
        peer = [r for r in by_product[p['peer_id']] if r['day'] in qualified_days]
        if 'product' in filters and not live:
            unfiltered = ledger(c,scenario,qualified_days,window['start'],window['end'],watermark,period)
            peer = [r for r in _scope_rows(unfiltered,peer_filters) if r['product_id']==p['peer_id']]
        peer_net = sum(r['net'] for r in peer)
        refund_rate = stats['refund_fen']/stats['paid_fen'] if stats['paid_fen'] else None
        ingredient_balance = stats['net_fen']-stats['units']*p['ingredient_cost_fen']
        previous = None
        old_day = (_day(days[-1])-timedelta(days=7)).isoformat()
        if live and p['launch_day']<=old_day:
            old = ledger(c,scenario,[old_day],window['start'],window['end'],minute,'today')
            previous = _money_rows([r for r in _scope_rows(old,filters) if r['product_id']==p['product_id']])
        complete_days = sum(day!=TODAY or minute>=CLOSE+5 for day in qualified_days)
        complete_trend = [item['net_fen'] for item in trend if not live and
                          (item['day']!=TODAY or minute>=CLOSE+5)]
        change = (sum(complete_trend[-3:])-sum(complete_trend[:3]))/3 if len(complete_trend)>=6 else None
        repeats = _repeat_orders(c,own) if not live else None
        recommendation, action = '继续观察','先补足 7 个完整观察日和至少 20 笔订单，再决定是否常驻。'
        if scenario=='stale' and TODAY in days:
            recommendation, action = '暂缓判断','交易同步后再复核销量、退款和成本。'
        elif not live and complete_days>=7 and stats['orders']>=20 and peer_net>0:
            ratio = stats['net_fen']/peer_net
            if ratio>=.8 and ingredient_balance>0 and refund_rate is not None and refund_rate<=.08:
                recommendation, action = '小批量保留','维持小批量供应，再用两周核对原料损耗、复购和高峰出杯。'
            else:
                recommendation, action = '缩量优化再测','先小批试卖，一次只改一个变量，例如配方或价格，再对比同档商品。'
        launches.append({**p,**stats,'age_days':age,'observed_days':len(qualified_days),
                         'sale_unit':'杯' if p['category1'] in DRINK_CATEGORIES else '件',
                         'complete_days':complete_days,'category_share':stats['net_fen']/category_net
                         if category_net>0 and 'product' not in filters else None,
                         'peer_net_fen':peer_net if peer else None,'refund_rate':refund_rate,
                         'complete_day_change_fen':round(change) if change is not None else None,
                         'repeat_sample':repeats,
                         'ingredient_balance_fen':ingredient_balance,'previous':previous,'trend':trend,
                         'recommendation':recommendation,'action':action})
    launch_winner = next((row for row in sorted(launches,key=lambda row:row['net_fen'],reverse=True)
                          if row['recommendation']=='小批量保留'),None)
    new_product_idea = (
        f"以「{launch_winner['name']}」为对照，沿用现有原料试一个低甜版本。保持规格与定价，试卖两周并积累至少20单，再比较净额、退款、损耗和复购。"
        if launch_winner else
        '选同品类稳定在售款作对照，用现有原料试一种配方或规格。先用小批量验证成交、退款与原料损耗，收集顾客反馈再决定扩大。'
    )
    return {'rows':launches,'period':period,'as_of':minute,
            'status':'partial' if scenario=='stale' and TODAY in days else 'ok' if launches else 'no_data',
            'note':'趋势采用确认交易的商品净销售额。模拟原料成本仅覆盖用料，余额还需覆盖其他成本。',
            'new_product_idea':new_product_idea,
            'source_refs':[f"launch:{row['product_id']}:{row['launch_day']}" for row in launches]}


def _eligible(rows, offer, start, end):
    return [row for row in rows if start<=row['minute']<end and row['category1']==offer['category']
            and row['channel']==offer['channel']]


def growth_offer(c, scenario, sales):
    """Find a named offer with redemptions and growth in the same slice."""
    window = sales['scope']
    minute = window['as_of']
    offers = c.execute("""SELECT * FROM offer_runs
        WHERE scenario=? AND day=? AND known_minute<=? AND starts<? AND ends>?""",
        (scenario, TODAY, minute, window['end'], window['start'])).fetchall()
    if not offers:
        return None
    current = ledger(c, scenario, window['current'], window['start'], window['end'], minute, 'hour')
    baseline = ledger(c, scenario, sales['baseline_dates'], window['start'], window['end'], minute, 'hour')
    candidates = []
    for offer in offers:
        start = max(window['start'], offer['starts'])
        end = min(window['end'], offer['ends'])
        current_slice = _eligible(current, offer, start, end)
        baseline_slice = _eligible(baseline, offer, start, end)
        if not baseline_slice:
            continue
        linked = {row['line_id'] for row in c.execute(
            'SELECT line_id FROM offer_lines WHERE offer_id=?', (offer['id'],))}
        orders = {row['id'] for row in current_slice if row['line_id'] in linked}
        increase = sum(row['net'] for row in current_slice)-sum(row['net'] for row in baseline_slice)
        if orders and increase > 0:
            candidates.append({'id':offer['id'], 'name':offer['name'],
                               'orders':len(orders), 'scope_change_fen':increase})
    return max(candidates, key=lambda offer: (offer['scope_change_fen'], offer['orders'], offer['id']), default=None)


def _offer_result(c, scenario, offer, day_rows, minute, allow_comparison):
    today = offer['day']==TODAY
    start, stop = offer['starts'], offer['ends']
    end = max(start,min(stop,minute)) if today else stop
    progress = (end-start)/(stop-start)
    applicable = _eligible(day_rows,offer,start,end)
    links = dict(c.execute('SELECT line_id,merchant_discount_fen FROM offer_lines WHERE offer_id=?',(offer['id'],)).fetchall())
    redeemed = [r for r in applicable if r['line_id'] in links]
    stats = _money_rows(redeemed)
    category_sales = _money_rows(applicable)['net_fen']
    control = []
    excluded = {r[0] for r in c.execute("""SELECT day FROM offer_runs
                WHERE category=? AND channel=? AND starts<? AND ends>?""",
                (offer['category'],offer['channel'],end,start))}
    if end>start and allow_comparison:
        for weeks in range(1,9):
            day = (_day(offer['day'])-timedelta(weeks=weeks)).isoformat()
            if day in excluded:
                continue
            sample = ledger(c,scenario,[day],start,end,minute,'today')
            if sample:
                control.append({'day':day,'net_fen':sum(r['net'] for r in _eligible(sample,offer,start,end))})
            if len(control)==4:
                break
    comparison = round(median(r['net_fen'] for r in control)) if len(control)>=3 else None
    lift = (category_sales-comparison)/comparison if comparison else None
    order_target = offer['goal_orders']*progress
    net_target = offer['goal_net_fen']*progress
    status = 'not_started' if end==start else 'met' if stats['orders']>=order_target and stats['net_fen']>=net_target else 'below'
    if today and scenario=='stale' and minute>825:
        status = 'partial'
    if status=='partial':
        advice = '先补齐交易和优惠核销，再复核效果。'
    elif status=='not_started':
        advice = '活动开始前确认目标、使用规则和履约能力。'
    elif status=='below':
        advice = '先核对入口曝光、适用品类和使用门槛，再决定是否调优惠。'
    elif lift is None:
        advice = '本轮目标进度达标。下轮预留可对照时段并记录补贴、退款和履约。'
    elif lift<=.05:
        advice = '达标但同渠道同品类净额未明显改善。优先缩小优惠范围，核对原价订单是否迁移。'
    else:
        advice = '达标且同期净额有改善。下一轮用同星期同时间留一场无优惠对照，预先设补贴上限，并比较总净额、退款和原价成交。'
    return {**offer,**stats,'elapsed_end':end,'progress':progress,'status':status,
            'elapsed_goal_orders':round(order_target,1),'elapsed_goal_net_fen':round(net_target),
            'discount_fen':sum(links[r['line_id']] for r in redeemed),'scope_net_fen':category_sales,
            'compare_net_fen':comparison,'compare_pct':lift,'control':control,'advice':advice}


def promotion_review(c,scenario,period,minute,rows=None,filters=None,question=''):
    window = scope(period,minute)
    days = window['current']
    filters = {k:v for k,v in (filters or {}).items() if v and v!='全部'}
    # Targets are set for the whole campaign audience. A narrower slice cannot inherit them.
    offers = [dict(r) for r in c.execute("""SELECT * FROM offer_runs WHERE day>=? AND day<=?
      AND ((day=? AND scenario=? AND known_minute<=?) OR (day<? AND scenario='base'))
      ORDER BY day DESC, starts""",(days[0],days[-1],TODAY,scenario,minute,TODAY))]
    offers = [r for r in offers if filters.get('category1',r['category'])==r['category']
              and filters.get('channel',r['channel'])==r['channel']]
    named = {r['name'] for r in offers if r['name'] in question}
    if named:
        offers = [r for r in offers if r['name'] in named]
    if set(filters)-{'category1','channel'} or period=='hour':
        return {'rows':[],'as_of':minute,'status':'unsupported_scope',
                'note':'活动目标按整场和完整对象评估，请切换今日、近7天或近28天及对应的品类或渠道。'}
    watermark = min(825,minute) if scenario=='stale' and TODAY in days else minute
    data = rows if rows is not None else ledger(c,scenario,days,window['start'],window['end'],watermark,period)
    results = [_offer_result(c,scenario,row,[r for r in data if r['day']==row['day']],minute,
                             scenario!='stale' or row['day']<TODAY or minute<=825) for row in offers]
    past = [row for row in results if row['day']<TODAY or row['elapsed_end']==row['ends']]
    improving = sum(row['compare_pct'] is not None and row['compare_pct']>.05 for row in past)
    return {'rows':results,'as_of':minute,'status':'partial' if any(row['status']=='partial' for row in results)
            else 'ok' if results else 'no_data',
            'goals_met':sum(row['status']=='met' for row in past),'finished':len(past),'observed_improving':improving,
            'comparable_finished':sum(row['compare_pct'] is not None for row in past),
            'note':'进度目标按已过营业时间线性分摊。同期比较匹配渠道、品类、星期与时段并剔除已知同档活动日，仍可能受天气、客流和供给共同影响。',
            'source_refs':[row['id'] for row in results]}


def live_overview(c, scenario, minute):
    launches = launched_products(c,scenario,'today',minute)
    watermark = min(minute,825) if launches['status']=='partial' else minute
    partial_day = minute<CLOSE+5 or launches['status']=='partial'
    if launches['rows']:
        first = min(_day(row['launch_day']) for row in launches['rows'])
        days = [(first+timedelta(days=offset)).isoformat() for offset in range((TODAY_DATE-first).days)]
        references = defaultdict(list)
        for row in c.execute("""SELECT l.product_id,h.product_id AS reference_id,h.launch_day AS reference_launch
                FROM product_launches l JOIN products p ON p.id=l.product_id
                JOIN products peer ON p.category1=peer.category1 AND p.category2=peer.category2
                JOIN historical_launches h ON h.product_id=peer.id
                WHERE h.launch_day<l.launch_day AND h.product_id<>l.product_id"""):
            references[row['product_id']].append(row)
        samples_by_product = {}
        read_days = set(days)
        for product in launches['rows']:
            samples = defaultdict(list)
            samples_by_product[product['product_id']] = samples
            for reference in references[product['product_id']]:
                launch = _day(reference['reference_launch'])
                length = min(product['age_days'],(_day(product['launch_day'])-launch).days)
                for index in range(length):
                    day = (launch+timedelta(days=index)).isoformat()
                    samples[index+1].append((reference['reference_id'],day))
                    read_days.add(day)
        quantities = defaultdict(int)
        same_time_quantities = defaultdict(int)
        observed = set()
        for row in ledger(c,scenario,sorted(read_days),OPEN,CLOSE,minute,'today'):
            key = row['product_id'],row['day']
            observed.add(row['day'])
            quantities[key] += row['qty']
            if row['minute']<watermark:
                same_time_quantities[key] += row['qty']
        for product in launches['rows']:
            product['daily_units'] = [
                {'day':day,'units':quantities[(product['product_id'],day)]}
                for day in days if day>=product['launch_day']
            ]
            product['daily_units'].append({
                'day':TODAY, 'units':product['units'], 'partial':partial_day,
            })
            averages = []
            for age,samples in sorted(samples_by_product[product['product_id']].items()):
                partial = partial_day and age==product['age_days']
                counts = same_time_quantities if partial else quantities
                values = [counts[(product_id,day)] for product_id,day in samples if day in observed]
                if len(values)>=2:
                    averages.append({'age':age,'partial':partial,'units':mean(values),'sample_count':len(values)})
            product['category_launch_average'] = averages
    launches['watermark'] = watermark
    return {'launches':launches,
            'promotions':promotion_review(c,scenario,'today',minute)}
