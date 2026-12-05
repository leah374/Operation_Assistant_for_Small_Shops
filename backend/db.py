import json, os, random, sqlite3
from pathlib import Path
from datetime import date, timedelta

ROOT = Path(__file__).resolve().parents[1]
DB = Path(os.environ.get('TEA_DB', ROOT / 'data' / 'tea.sqlite3'))
TODAY = '2026-12-02'
SCENARIOS = {'supply':'鲜果原料待核实','demand':'雨天商圈需求下滑','channel':'外卖暂停接单','delivery_check':'外卖订单异常待确认','promotion':'活动拉动增长','price':'优惠加深、金额下滑','service':'出杯延迟与退款','mixed':'供给与天气共同变化','normal':'平稳经营','stale':'订单数据延迟'}
PRODUCTS = [
 ('p01','茉莉奶绿','茶乳饮品','经典奶茶',1600,'茉莉'),('p02','黑糖珍珠','茶乳饮品','经典奶茶',1900,'红茶'),
 ('p03','桂花轻乳','茶乳饮品','轻乳茶',1900,'乌龙'),('p04','白桃轻乳','茶乳饮品','轻乳茶',2000,'乌龙'),
 ('p05','多肉葡萄','鲜果饮品','葡萄果茶',2200,'葡萄'),('p06','芝士葡萄','鲜果饮品','葡萄果茶',2500,'葡萄'),
 ('p07','生椰芒芒','鲜果饮品','芒果果茶',2300,'芒果'),('p08','杨枝甘露','鲜果饮品','芒果果茶',2400,'芒果'),
 ('p09','手打柠檬茶','鲜果饮品','柠檬果茶',1800,'柠檬'),('p10','鸭屎香纯茶','原叶茶','纯茶',1200,'乌龙'),
 ('p11','茉莉冷泡','原叶茶','纯茶',1200,'茉莉'),('p12','迷你蛋糕','小食甜点','蛋糕',1500,'其他')]
RECIPES = [
 ('p01','茉莉茶汤',220,'ml'),('p01','牛乳',100,'ml'),('p02','红茶汤',200,'ml'),('p02','牛乳',100,'ml'),('p02','珍珠',70,'g'),
 ('p03','乌龙茶汤',180,'ml'),('p03','牛乳',120,'ml'),('p04','乌龙茶汤',180,'ml'),('p04','牛乳',120,'ml'),
 ('p05','葡萄果粒',110,'g'),('p05','茶汤',180,'ml'),('p06','葡萄果粒',120,'g'),('p06','牛乳',80,'ml'),
 ('p07','芒果果肉',120,'g'),('p07','椰乳',100,'ml'),('p08','芒果果肉',130,'g'),('p08','椰乳',90,'ml'),
 ('p09','柠檬',65,'g'),('p09','茶汤',220,'ml'),('p10','乌龙茶汤',260,'ml'),('p11','茉莉茶汤',260,'ml'),('p12','蛋糕胚',1,'份')]

class Connection(sqlite3.Connection):
    def __exit__(self,*args):
        try:return super().__exit__(*args)
        finally:self.close()

def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c=sqlite3.connect(DB, timeout=20, factory=Connection)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON'); c.execute('PRAGMA busy_timeout=20000')
    return c

def init():
    with connect() as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS products(id TEXT PRIMARY KEY,name TEXT,category1 TEXT,category2 TEXT,price INTEGER,ingredient TEXT);
        CREATE TABLE IF NOT EXISTS recipe_ingredients(product_id TEXT REFERENCES products(id),ingredient TEXT,amount REAL,unit TEXT,PRIMARY KEY(product_id,ingredient));
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,shop TEXT,scenario TEXT,day TEXT,minute INTEGER,available_minute INTEGER,channel TEXT,fulfillment TEXT,customer TEXT,discount_class TEXT,business TEXT,gross INTEGER,discount INTEGER,paid INTEGER,status TEXT);
        CREATE INDEX IF NOT EXISTS ix_orders_scope ON orders(shop,scenario,day,minute);
        CREATE TABLE IF NOT EXISTS lines(id TEXT PRIMARY KEY,order_id TEXT REFERENCES orders(id),product_id TEXT REFERENCES products(id),qty INTEGER,paid INTEGER);
        CREATE TABLE IF NOT EXISTS refunds(id TEXT PRIMARY KEY,line_id TEXT REFERENCES lines(id),amount INTEGER,status TEXT,available_day TEXT,available_minute INTEGER,reason TEXT);
        CREATE INDEX IF NOT EXISTS ix_lines_order ON lines(order_id);
        CREATE INDEX IF NOT EXISTS ix_refunds_line ON refunds(line_id,status);
        CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY,scenario TEXT,day TEXT,start_minute INTEGER,end_minute INTEGER,available_day TEXT,available_minute INTEGER,type TEXT,category TEXT,channel TEXT,source TEXT,status TEXT,payload TEXT);
        CREATE TABLE IF NOT EXISTS traffic(id TEXT PRIMARY KEY,scenario TEXT,day TEXT,hour INTEGER,channel TEXT,visits INTEGER,paid_orders INTEGER,coverage REAL);
        CREATE TABLE IF NOT EXISTS ads(id TEXT PRIMARY KEY,scenario TEXT,day TEXT,hour INTEGER,plan TEXT,creative TEXT,spend INTEGER,impressions INTEGER,clicks INTEGER,attributed_sales INTEGER,conversions INTEGER);
        CREATE INDEX IF NOT EXISTS ix_ads_scope ON ads(scenario,day,hour);
        CREATE TABLE IF NOT EXISTS onsite(id TEXT PRIMARY KEY,scenario TEXT,day TEXT,start_minute INTEGER,end_minute INTEGER,category TEXT,channel TEXT,type TEXT,note TEXT,status TEXT,created_at TEXT,available_minute INTEGER,version INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,kind TEXT,scenario TEXT,request_key TEXT UNIQUE,created_at TEXT,payload TEXT);
        CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY,scenario TEXT,question TEXT,period TEXT,filters TEXT,status TEXT,revision INTEGER,created_at TEXT,updated_at TEXT,as_of INTEGER);
        CREATE TABLE IF NOT EXISTS revisions(case_id TEXT REFERENCES cases(id),version INTEGER,created_at TEXT,payload TEXT,PRIMARY KEY(case_id,version));
        CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY,kind TEXT,title TEXT,scenario TEXT,category TEXT,symptom TEXT,content TEXT,source_id TEXT,status TEXT,valid_from TEXT,valid_until TEXT,version INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS memory_versions(id TEXT,version INTEGER,payload TEXT,PRIMARY KEY(id,version));
        CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY,case_id TEXT,revision INTEGER,title TEXT,owner TEXT,due TEXT,status TEXT,success_metric TEXT,stop_rule TEXT,note TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT,at TEXT,entity TEXT,entity_id TEXT,action TEXT,payload TEXT);
        CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY,scenario TEXT,title TEXT,active_case TEXT,created_at TEXT,updated_at TEXT);
        CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,conversation_id TEXT REFERENCES conversations(id),role TEXT,kind TEXT,text TEXT,payload TEXT,created_at TEXT);
        CREATE INDEX IF NOT EXISTS ix_messages_conversation ON messages(conversation_id);
        CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,conversation_id TEXT REFERENCES conversations(id),
          scenario TEXT NOT NULL,kind TEXT NOT NULL,status TEXT NOT NULL,subject TEXT NOT NULL,
          period TEXT,filters TEXT NOT NULL,case_id TEXT,source_id TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ix_tasks_conversation ON tasks(conversation_id,updated_at);
        CREATE TABLE IF NOT EXISTS task_events(id INTEGER PRIMARY KEY AUTOINCREMENT,task_id TEXT REFERENCES tasks(id),
          created_at TEXT NOT NULL,kind TEXT NOT NULL,payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS trace_outbox(
          event_key TEXT PRIMARY KEY, trace_id TEXT NOT NULL, task_id TEXT, run_id TEXT,
          kind TEXT NOT NULL, scenario TEXT NOT NULL, payload TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
          next_attempt_at INTEGER NOT NULL DEFAULT 0, last_error TEXT,
          created_at TEXT NOT NULL, delivered_at TEXT);
        CREATE INDEX IF NOT EXISTS ix_trace_outbox_delivery ON trace_outbox(status,next_attempt_at);
        CREATE INDEX IF NOT EXISTS ix_trace_outbox_task ON trace_outbox(task_id,created_at);
        ''')
        if not any(r['name']=='active_task' for r in c.execute('PRAGMA table_info(conversations)')):
            c.execute('ALTER TABLE conversations ADD COLUMN active_task TEXT')
        if not c.execute("SELECT 1 FROM settings WHERE key='poll_interval_minutes'").fetchone():
            set_setting(c,'poll_interval_minutes',15)
            set_setting(c,'poll_due_at',0)
            if c.execute("SELECT 1 FROM settings WHERE key='auto'").fetchone():
                set_setting(c,'auto','false')
        from .analysis_data import migrate as migrate_analysis
        from .footfall import migrate as migrate_footfall
        from .merchandising import migrate as migrate_merchandising
        from .external_feed import migrate as migrate_external_feed
        from .wind_preferences import migrate as migrate_wind
        migrate_wind(c)
        from .wind_daily import migrate as migrate_wind_daily
        migrate_wind_daily(c)
        from .shop_memory import migrate as migrate_memory
        migrate_memory(c)
        if c.execute('SELECT count(*) FROM products').fetchone()[0]:
            if not c.execute('SELECT 1 FROM recipe_ingredients LIMIT 1').fetchone():c.executemany('INSERT INTO recipe_ingredients VALUES(?,?,?,?)',RECIPES)
            from .daily_data import migrate
            migrate(c)
            seed_delivery_check(c)
            migrate_analysis(c)
            migrate_footfall(c)
            migrate_merchandising(c)
            migrate_external_feed(c)
            return
        c.executemany('INSERT INTO products VALUES(?,?,?,?,?,?)',PRODUCTS)
        c.executemany('INSERT INTO recipe_ingredients VALUES(?,?,?,?)',RECIPES)
        c.executemany('INSERT INTO settings VALUES(?,?)',[('scenario','supply'),('minute','870'),('auto','false'),('daily_slot','')])
        for i in range(63,0,-1): seed_day(c,(date.fromisoformat(TODAY)-timedelta(days=i)).isoformat(),'base')
        for scenario in SCENARIOS: seed_day(c,TODAY,scenario)
        seed_signals(c)
        from .daily_data import migrate
        migrate(c)
        seed_delivery_check(c)
        migrate_analysis(c)
        migrate_footfall(c)
        migrate_merchandising(c)
        migrate_external_feed(c)

def seed_day(c,day,scenario):
    rnd=random.Random(day+scenario); weekday=date.fromisoformat(day).weekday()
    daily=1+((date.fromisoformat(day).toordinal()%5)-2)*.015
    shape=[7,10,15,24,32,35,29,22,17,22,31,27,17,9]
    for h,n in enumerate(shape,8):
        count=round(n*daily*(1.15 if weekday>=5 else 1))
        if scenario=='promotion' and 12<=h<=16: count=round(count*1.65)
        accepted={k:0 for k in ['店内收银','自有小程序','美团外卖','抖音到店']}
        for j in range(count):
            minute=h*60+int((j+.5)*60/count)
            channel=['店内收银','店内收银','自有小程序','美团外卖','抖音到店'][j%5]
            p=PRODUCTS[(j*7+h)%len(PRODUCTS)]
            if scenario in ['supply','mixed'] and 12<=h<16 and p[2]=='鲜果饮品' and j%4!=0: continue
            if scenario in ['demand','mixed'] and h>=11 and channel!='美团外卖' and j%3==0: continue
            if scenario in ('channel','delivery_check') and 12<=h<16 and channel=='美团外卖': continue
            if scenario=='service' and 12<=h<16 and j%4==0: continue
            oid=f'{scenario}:{day}:{h}:{j}'; items=[p]
            if j%6==0: items.append(PRODUCTS[(j+h+3)%len(PRODUCTS)])
            gross=sum(x[4] for x in items); rate=.25 if scenario=='price' and h>=12 else .12 if scenario=='promotion' and h>=12 else .05 if j%4==0 else 0
            discount=round(gross*rate); paid=gross-discount
            cls='仅团购券' if channel=='抖音到店' else '仅其他优惠' if discount else '无优惠'
            fulfill='外卖配送' if channel=='美团外卖' else '到店自提' if channel=='自有小程序' else '现场即取'
            customer=['新客','老客','老客','未识别'][j%4]
            c.execute('INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(oid,'tea_001',scenario,day,minute,minute+2,channel,fulfill,customer,cls,'企业团单' if len(items)>1 and j%18==0 else '预订单' if j%19==0 else '普通零售',gross,discount,paid,'confirmed'))
            remaining=paid
            for k,item in enumerate(items):
                part=remaining if k==len(items)-1 else paid*item[4]//gross;remaining-=part
                lid=oid+':'+str(k);c.execute('INSERT INTO lines VALUES(?,?,?,?,?)',(lid,oid,item[0],1,part))
                if (scenario=='service' and 12<=h<16 and j%7==0) or (h==10 and j==0):
                    c.execute('INSERT INTO refunds VALUES(?,?,?,?,?,?,?)',('r:'+lid,lid,part,'success',day,minute+18,'等待太久' if scenario=='service' else '商品问题'))
            accepted[channel]+=1
        for channel,orders in accepted.items():
            # 同一渠道访问与去重支付单量匹配；线下没有客流设备，覆盖率未知。
            visits=round(orders/.22) if channel!='店内收银' else 0
            if scenario=='delivery_check' and 12<=h<16 and channel=='美团外卖':
                visits=round(sum(j%5==3 for j in range(count))/.22)
            c.execute('INSERT INTO traffic VALUES(?,?,?,?,?,?,?,?)',(f'{scenario}:{day}:{h}:{channel}',scenario,day,h,channel,visits,orders,1 if visits else 0))
        for k in range(4):
            spend=800+k*90; sales=4500+k*800
            if scenario in ['demand','mixed']: sales=round(sales*.65)
            if scenario=='promotion': sales=round(sales*1.5);spend=round(spend*1.2)
            c.execute('INSERT INTO ads VALUES(?,?,?,?,?,?,?,?,?,?,?)',(f'{scenario}:{day}:{h}:{k}',scenario,day,h,['双杯到店券','招牌轻乳茶'][k//2],['葡萄口播','门店实拍','桂花制作','顾客反馈'][k],spend,1200+k*100,45+k*4,sales,3+k))

def seed_delivery_check(c):
    """The merchant has no platform operation log until they confirm the incident."""
    scenario='delivery_check'
    if not c.execute('SELECT 1 FROM orders WHERE scenario=? LIMIT 1',(scenario,)).fetchone():
        seed_day(c,TODAY,scenario)
    c.execute('''INSERT OR IGNORE INTO source_watermarks
        (id,scenario,day,source,complete_through,available_minute,quality,coverage)
        SELECT replace(id,'watermark:channel:','watermark:delivery_check:'),
               'delivery_check',day,source,complete_through,available_minute,quality,coverage
        FROM source_watermarks WHERE scenario='channel' AND day=?''',(TODAY,))
    c.execute('''INSERT OR IGNORE INTO signals
        SELECT replace(id,'channel:','delivery_check:'),'delivery_check',day,start_minute,end_minute,
               available_day,available_minute,type,category,channel,source,status,payload
        FROM signals WHERE scenario='channel' AND type IN ('competitor','calendar')''')


def seed_signals(c):
    rows=[('supply','stock_warning',720,960,'鲜果饮品','全部','库存账本','unknown',{'fact':'葡萄账面余量偏低；实际可售状态未登记','value':None}),
    ('mixed','stock_warning',720,960,'鲜果饮品','全部','库存账本','unknown',{'fact':'原料供应存在待核查风险','value':None}),
    ('channel','channel_pause',720,960,'全部','美团外卖','接单设置日志','confirmed',{'fact':'外卖接单开关被关闭'}),
    ('promotion','promotion',720,1020,'全部','全部','活动配置','confirmed',{'fact':'午后双杯活动生效，店主承担优惠','discount_rate':.12}),
    ('price','price',720,1320,'全部','全部','价格与优惠配置','confirmed',{'fact':'优惠力度从常规约5%提高到25%'}),
    ('service','service',720,960,'全部','全部','KDS与退款明细','confirmed',{'fact':'出杯P90为22分钟；可观测样本62单，成功退款增加','p90':22,'coverage':.82}),
    ('demand','weather',660,1320,'全部','全部','模拟逐小时天气','confirmed',{'fact':'11:00起持续降雨，降雨强度4毫米/小时','rain_mm':4}),
    ('mixed','weather',660,1320,'全部','全部','模拟逐小时天气','confirmed',{'fact':'11:00起降雨','rain_mm':4}),
    ('demand','peer',660,1320,'全部','全部','模拟同商圈茶饮样本','confirmed',{'fact':'同商圈8家茶饮销售额同口径下降18%','change':-.18,'sample':8,'region':'大学城商圈'}),
    ('mixed','peer',660,1320,'全部','全部','模拟同商圈茶饮样本','confirmed',{'fact':'同商圈茶饮下降8%','change':-.08,'sample':8,'region':'大学城商圈'})]
    for i,(sc,typ,start,end,cat,ch,source,status,payload) in enumerate(rows):
        c.execute('INSERT INTO signals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(f'sig{i}',sc,TODAY,start,end,TODAY,start,typ,cat,ch,source,status,json.dumps(payload,ensure_ascii=False)))
    # 反证：竞品优惠晚于午后异动，不得解释午市销售下降。
    for sc in SCENARIOS:
        for typ,payload in [('competitor',{'fact':'附近竞品18:00开始优惠，当前午后尚未生效','region':'大学城商圈'}),('calendar',{'fact':'普通工作日，无节假日或学校放假记录'})]:
            c.execute('INSERT INTO signals VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',(f'{sc}:{typ}',sc,TODAY,1080 if typ=='competitor' else 0,1440,TODAY,480,typ,'全部','全部','模拟公开活动与营业日历','confirmed',json.dumps(payload,ensure_ascii=False)))

def setting(c,key): return c.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()[0]
def set_setting(c,key,value): c.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,str(value)))
def dump(value): return json.dumps(value,ensure_ascii=False,separators=(',',':'))
