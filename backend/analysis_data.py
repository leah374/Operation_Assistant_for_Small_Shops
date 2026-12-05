"""Optional evidence sources for diagnostics, with reproducible simulated coverage."""
from .db import TODAY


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
