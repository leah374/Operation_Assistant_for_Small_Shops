"""Optional evidence sources for diagnostics, with reproducible simulated coverage."""
from .db import TODAY

POSITIVE_FEEDBACK = (
    '甜度备注有按要求做，这杯很合口味。',
    '取饮品挺顺利的，店员也很耐心。',
    '茶味很清爽，喝完不会腻。',
    '这次封口很牢，带回去也没洒。',
    '点单后很快就做好了，下次还会来。',
    '小料给得刚好，口感不错。',
)
NEGATIVE_FEEDBACK = (
    '点了少冰，拿到手感觉冰还是多了点。',
    '杯盖边上有点漏，拿的时候不太方便。',
    '希望甜度能再做淡一些，这杯有点甜。',
)
SLOW_FEEDBACK = (
    '等得比预期久，希望忙的时候能提前说一下。',
    '等取饮品的时间比预期长，想早点知道进度。',
)


def feedback_tone(text):
    if text == '出杯及时' or text in POSITIVE_FEEDBACK:
        return 'positive'
    if text == '等待时间较长' or text in NEGATIVE_FEEDBACK or text in SLOW_FEEDBACK:
        return 'negative'
    return 'neutral'


def _migrate_demo_observations(connection):
    if connection.execute("SELECT 1 FROM settings WHERE key='analysis_demo_observations_v2'").fetchone():
        return
    rows = connection.execute("""SELECT s.order_id, s.feedback,
        row_number() OVER (PARTITION BY o.scenario, o.day ORDER BY s.feedback_minute,s.order_id) AS position
        FROM service_observations s JOIN orders o ON o.id=s.order_id
        WHERE s.feedback IN ('出杯及时','等待时间较长')""").fetchall()
    updates = []
    for row in rows:
        position = row['position']-1
        if row['feedback']=='等待时间较长':
            feedback = SLOW_FEEDBACK[position % len(SLOW_FEEDBACK)]
        elif position % 6 == 4:
            feedback = NEGATIVE_FEEDBACK[position // 6 % len(NEGATIVE_FEEDBACK)]
        else:
            feedback = POSITIVE_FEEDBACK[position % len(POSITIVE_FEEDBACK)]
        updates.append((feedback,row['order_id']))
    connection.executemany('UPDATE service_observations SET feedback=? WHERE order_id=?', updates)
    connection.execute("""INSERT OR IGNORE INTO signals
        (id,scenario,day,start_minute,end_minute,available_day,available_minute,type,category,channel,source,status,payload)
        VALUES(?,'promotion',?,860,960,?,860,'prep_note','茶乳饮品','店内收银','模拟现场记录','reported',?)""",
        ('promotion:prep-note:tapioca', TODAY, TODAY,
         '{"fact":"备料台的珍珠已用完，正在核对后仓余量和下一批备料时间。"}'))
    connection.execute("INSERT INTO settings VALUES ('analysis_demo_observations_v2','true')")


def migrate(connection):
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS analysis_ledger (
            case_id TEXT PRIMARY KEY REFERENCES cases(id), context_key TEXT NOT NULL,
            payload BLOB NOT NULL
        );
        CREATE TABLE IF NOT EXISTS service_observations (
            order_id TEXT PRIMARY KEY REFERENCES orders(id), ready_minute INTEGER NOT NULL,
            wait_minutes INTEGER NOT NULL, feedback TEXT, feedback_minute INTEGER
        );
        CREATE TABLE IF NOT EXISTS analysis_customer_ids (
            order_id TEXT PRIMARY KEY REFERENCES orders(id), customer_id TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS voucher_store_links (
            order_id TEXT PRIMARY KEY REFERENCES orders(id), plan TEXT NOT NULL,
            creative TEXT, purchased_day TEXT NOT NULL, available_minute INTEGER NOT NULL
        );
    """)
    if connection.execute("SELECT 1 FROM settings WHERE key='analysis_sources_v1'").fetchone():
        _migrate_demo_observations(connection)
        return
    orders = connection.execute("""
        SELECT id, scenario, day, minute, customer, channel FROM orders
        ORDER BY day, scenario, minute, id
    """)
    service, customers, vouchers = [], [], []
    for index, row in enumerate(orders):
        if index % 5 != 0:
            busy = row['scenario'] == 'service' and 720 <= row['minute'] < 960
            wait = 9 + index % 14 if busy else 2 + index % 6
            feedback = ('等待时间较长' if busy else '出杯及时') if index % 17 == 0 else None
            service.append((row['id'], row['minute'] + wait, wait, feedback,
                            row['minute'] + wait + 10 if feedback else None))
        if row['customer'] != '未识别' and index % 5 != 0:
            key = 'guest:' + row['id'] if row['customer'] == '新客' else f'returning:{index % 103}'
            customers.append((row['id'], key))
        if (row['day'] == TODAY and row['scenario'] == 'promotion'
                and row['channel'] == '抖音到店' and index % 3 == 0):
            vouchers.append((row['id'], '双杯到店券', '门店实拍', TODAY, row['minute'] + 15))
    connection.executemany("INSERT OR IGNORE INTO service_observations VALUES(?,?,?,?,?)", service)
    connection.executemany("INSERT OR IGNORE INTO analysis_customer_ids VALUES(?,?)", customers)
    connection.executemany("INSERT OR IGNORE INTO voucher_store_links VALUES(?,?,?,?,?)", vouchers)
    connection.execute("INSERT OR IGNORE INTO settings VALUES ('analysis_sources_v1','true')")
    _migrate_demo_observations(connection)
