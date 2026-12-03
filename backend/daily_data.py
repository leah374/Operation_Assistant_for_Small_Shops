"""Deterministic fixtures for closing reports. All dates are replay dates, all sources simulated."""
import json
from datetime import date, timedelta
from .db import TODAY, SCENARIOS, dump


def migrate(c):
    c.executescript('''
    CREATE TABLE IF NOT EXISTS store_profiles(
      store_id TEXT PRIMARY KEY,name TEXT,timezone TEXT,region TEXT,adcode TEXT,
      opens INTEGER,closes INTEGER,channels TEXT,source_mode TEXT);
    CREATE TABLE IF NOT EXISTS daily_schedule(
      store_id TEXT PRIMARY KEY,enabled INTEGER,trigger_time TEXT,clock_mode TEXT,
      timezone TEXT,model_enabled INTEGER,updated_at TEXT);
    CREATE TABLE IF NOT EXISTS source_watermarks(
      id TEXT PRIMARY KEY,scenario TEXT,day TEXT,source TEXT,complete_through INTEGER,
      available_minute INTEGER,quality TEXT,coverage REAL);
    CREATE TABLE IF NOT EXISTS external_snapshots(
      id TEXT PRIMARY KEY,scenario TEXT,kind TEXT,target_day TEXT,region TEXT,
      starts INTEGER,ends INTEGER,published_at TEXT,fetched_at TEXT,
      verification TEXT,quality TEXT,source_name TEXT,source_url TEXT,payload TEXT);
    CREATE INDEX IF NOT EXISTS ix_external_target ON external_snapshots(scenario,target_day,published_at);
    CREATE TABLE IF NOT EXISTS planned_operations(
      id TEXT PRIMARY KEY,scenario TEXT,target_day TEXT,kind TEXT,category TEXT,channel TEXT,
      starts INTEGER,ends INTEGER,status TEXT,known_at TEXT,payload TEXT);
    CREATE TABLE IF NOT EXISTS campaign_schedule(
      id TEXT PRIMARY KEY,scenario TEXT,target_day TEXT,category TEXT,channel TEXT,
      starts INTEGER,ends INTEGER,status TEXT,known_at TEXT,payload TEXT);
    CREATE TABLE IF NOT EXISTS supply_commitments(
      id TEXT PRIMARY KEY,scenario TEXT,target_day TEXT,ingredient TEXT,quantity REAL,unit TEXT,
      due_minute INTEGER,status TEXT,known_at TEXT,payload TEXT);
    CREATE TABLE IF NOT EXISTS preorder_commitments(
      id TEXT PRIMARY KEY,scenario TEXT,fulfill_day TEXT,fulfill_minute INTEGER,status TEXT,
      units INTEGER,paid_fen INTEGER,payment_day TEXT,known_at TEXT,payload TEXT);
    CREATE TABLE IF NOT EXISTS daily_clarifications(
      id TEXT PRIMARY KEY,report_id TEXT,scenario TEXT,answer TEXT,note TEXT,created_at TEXT,payload TEXT);
    CREATE TABLE IF NOT EXISTS daily_evidence(
      id TEXT PRIMARY KEY,report_id TEXT,kind TEXT,label TEXT,payload TEXT);
    CREATE INDEX IF NOT EXISTS ix_daily_evidence_report ON daily_evidence(report_id);
    CREATE TABLE IF NOT EXISTS daily_report_versions(
      id TEXT PRIMARY KEY,family_id TEXT,scenario TEXT,business_date TEXT,version INTEGER,
      created_at TEXT,payload TEXT,UNIQUE(family_id,version));
    CREATE TABLE IF NOT EXISTS daily_jobs(
      job_key TEXT PRIMARY KEY,report_id TEXT,completed_at TEXT);
    ''')
    c.execute('INSERT OR IGNORE INTO store_profiles VALUES(?,?,?,?,?,?,?,?,?)',
              ('tea_001','青禾茶饮 · 大学城店','Asia/Shanghai','大学城商圈','demo_area',480,1320,
               dump(['店内收银','自有小程序','美团外卖','抖音到店']),'simulated'))
    c.execute('INSERT OR IGNORE INTO daily_schedule VALUES(?,?,?,?,?,?,?)',
              ('tea_001',1,'22:10','replay','Asia/Shanghai',1,TODAY+'T08:00:00+08:00'))
    if c.execute("SELECT 1 FROM settings WHERE key='daily_fixture_v1'").fetchone():
        return
    # 63 observed historical days + today + seven known/planned future days.
    first=date.fromisoformat(TODAY)-timedelta(days=63)
    last=date.fromisoformat(TODAY)+timedelta(days=7)
    for offset in range((last-first).days+1):
        day=first+timedelta(days=offset);ds=day.isoformat();known=(day-timedelta(days=1)).isoformat()+'T18:00:00+08:00'
        scenarios=list(SCENARIOS) if ds>=TODAY else ['base']
        for sc in scenarios:
            rain=(day.toordinal()%6==0) or (sc in ('demand','mixed') and ds>=TODAY)
            for kind,start,end,payload in [
                ('weather',660,1080,{'fact':'午后有降雨预报，营业前需复查' if rain else '天气预报以多云为主',
                    'temperature_min_c':12+(day.day%4),'temperature_max_c':20+(day.day%4),
                    'rain_probability':.75 if rain else .15,'rain_mm':4 if rain else 0,'is_forecast':True}),
                ('calendar',0,1440,{'fact':'周末营业日' if day.weekday()>=5 else '普通工作日；学校临时安排未确认',
                    'weekday':day.weekday(),'is_weekend':day.weekday()>=5,'holiday_status':'none_in_demo_calendar',
                    'school_calendar':'unknown'})]:
                eid=f'ext:{sc}:{ds}:{kind}'
                c.execute('INSERT OR IGNORE INTO external_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (eid,sc,kind,ds,'大学城商圈',start,end,known,known,'simulated_forecast' if kind=='weather' else 'simulated_calendar',
                     'ok','模拟天气预报' if kind=='weather' else '模拟营业日历',None,dump(payload)))
            if ds>=TODAY:
                op=f'plan:{sc}:{ds}:hours'
                c.execute('INSERT OR IGNORE INTO planned_operations VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (op,sc,ds,'hours','全部','全部',480,1320,'confirmed',known,dump({'fact':'计划08:00—22:00营业','opens':480,'closes':1320})))
                c.execute('INSERT OR IGNORE INTO planned_operations VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (f'plan:{sc}:{ds}:staff',sc,ds,'staffing','全部','全部',660,1080,'confirmed',known,
                     dump({'fact':'午后计划3人值班，实际到岗营业前确认','planned_people':3,'actual_attendance':None})))
                c.execute('INSERT OR IGNORE INTO supply_commitments VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (f'delivery:{sc}:{ds}:grape',sc,ds,'葡萄果粒',5000,'g',630,
                     'awaiting_confirmation' if sc in ('supply','mixed') else 'confirmed',known,
                     dump({'fact':'葡萄果粒补货计划10:30到店','on_hand':None,'is_physical_count':False})))
                c.execute('INSERT OR IGNORE INTO preorder_commitments VALUES(?,?,?,?,?,?,?,?,?,?)',
                    (f'preorder:{sc}:{ds}',sc,ds,720,'confirmed',12,18000,(day-timedelta(days=1)).isoformat(),known,
                     dump({'fact':'企业预订12份，已提前支付；履约需备料，但不能再次增加明日销售额',
                           'represented_in_sales':False,'record_type':'capacity_reservation_only'})))
                if sc in ('promotion','price'):
                    c.execute('INSERT OR IGNORE INTO campaign_schedule VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (f'campaign:{sc}:{ds}',sc,ds,'茶乳饮品','店内收银',720,1020,'confirmed',known,
                         dump({'fact':'午后双杯优惠排期已确认','discount_rate':.12,'funded_by':'merchant','sales_lift_estimate':None})))
                if sc in ('promotion','mixed'):
                    c.execute('INSERT OR IGNORE INTO external_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (f'ext:{sc}:{ds}:district',sc,'district',ds,'大学城商圈',1020,1200,known,known,
                         'simulated_organizer_notice','ok','模拟园区主办方公告',None,
                         dump({'fact':'园区17:00—20:00有社团市集，距门店约400米','distance_m':400,'attendance':None})))
                # Future publication: must never appear in the previous night's report.
                c.execute('INSERT OR IGNORE INTO external_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (f'ext:{sc}:{ds}:late',sc,'competitor',ds,'大学城商圈',1080,1320,ds+'T10:00:00+08:00',ds+'T10:05:00+08:00',
                     'unverified','ok','模拟竞品公开动态',None,dump({'fact':'次日才发布的竞品优惠，前日晚报不可提前知道'})))
            if ds<=TODAY:
                for source in ['pos','miniapp','delivery','douyin','refunds']:
                    c.execute('INSERT OR IGNORE INTO source_watermarks VALUES(?,?,?,?,?,?,?,?)',
                        (f'watermark:{sc}:{ds}:{source}',sc,ds,source,825 if sc=='stale' else 1320,
                         0,'delayed' if sc=='stale' else 'ok',1.0))
    c.execute("INSERT INTO settings VALUES('daily_fixture_v1','true')")


def schedule(c):
    return dict(c.execute("SELECT * FROM daily_schedule WHERE store_id='tea_001'").fetchone())


def update_schedule(c,data):
    from .agent import now
    old=schedule(c)
    for key in ('enabled','model_enabled'):
        if key in data:
            if not isinstance(data[key],bool):raise ValueError(key+' 必须为true或false')
            old[key]=int(data[key])
    if 'trigger_time' in data:
        import re
        if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',str(data['trigger_time'])):raise ValueError('触发时间格式应为HH:MM')
        old['trigger_time']=data['trigger_time']
    if 'clock_mode' in data:
        if data['clock_mode'] not in ('replay','wall'):raise ValueError('时钟模式应为replay或wall')
        old['clock_mode']=data['clock_mode']
    c.execute('UPDATE daily_schedule SET enabled=?,trigger_time=?,clock_mode=?,model_enabled=?,updated_at=? WHERE store_id=?',
        (old['enabled'],old['trigger_time'],old['clock_mode'],old['model_enabled'],now(),'tea_001'))
    return schedule(c)
