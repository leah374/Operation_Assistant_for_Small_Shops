"""External attribution sources over the demo's published and observed snapshots."""
import json
from datetime import date, timedelta

from .db import TODAY

TOPICS = {
    'get_local_market_signals': ('local_market','本地消费与同行',('peer','season','consumption')),
    'get_neighborhood_signals': ('neighborhood','周边通行与商圈',('district','local')),
    'get_online_trend_signals': ('online','网络热点与人群趋势',('online','hotspot','audience')),
    'get_competitor_signals': ('competition','竞品动作',('competitor',)),
    'get_weather_observations': ('weather','天气观测与预报',('weather',)),
    'get_local_event_signals': ('events','本地活动与突发事件',('event','local')),
    'get_calendar_signals': ('calendar','节假日与营业日历',('calendar',)),
}
EXTERNAL_TYPES = frozenset(kind for _,_,kinds in TOPICS.values() for kind in kinds)


def _snapshot_item(row, window, minute, store_region):
    data=json.loads(row['payload'])
    day=row['target_day']
    until=data.get('until_day',day)
    state=data.get('feed_status') or (
        'forecast' if row['kind']=='weather' else
        'unverified' if row['verification']=='unverified' else 'scheduled'
    )
    overlaps=any(day<=observed<=until and row['ends']>window['start']
                 and row['starts']<(window['end'] if observed==window['current'][-1] else 1320)
                 for observed in window['current'])
    time_relation=('future' if (day,row['starts'])>(TODAY,minute)
                   else 'overlap' if overlaps else 'outside_window')
    return {'id':row['id'],'kind':row['kind'],'title':data.get('title',data.get('fact','')),
            'fact':data.get('fact'),
            'status':state,'region':row['region'],'source':row['source_name'],'source_url':row['source_url'],
            'day':day,'until_day':until,'start_minute':row['starts'],'end_minute':row['ends'],
            'published_at':row['published_at'],'available_at':row['fetched_at'],'time_relation':time_relation,
            'region_match':row['region']==store_region,'coverage':data.get('sample_scope'),
            'limitations':data.get('limits'),'evidence_role':'context'}


def read_topics(connection, scenario, minute, period, tools=tuple(TOPICS), detail_topics=()):
    from .tools import get_events, scope
    window=scope(period,minute)
    observed=get_events(connection,scenario,period,external=True,minute=minute)['rows']
    store_region=connection.execute("SELECT region FROM store_profiles WHERE store_id='tea_001'").fetchone()[0]
    kinds=sorted({kind for tool in tools for kind in TOPICS[tool][2]})
    sql_kinds=','.join('?' for _ in kinds)
    as_of=f'{TODAY}T{minute//60:02d}:{minute%60:02d}:00+08:00'
    earliest=(date.fromisoformat(window['current'][0])-timedelta(days=28)).isoformat()
    snapshots=connection.execute(f"""SELECT * FROM external_snapshots WHERE (scenario=? OR (scenario='base' AND target_day<?)) AND kind IN ({sql_kinds})
        AND target_day BETWEEN ? AND ? AND published_at<=? AND fetched_at<=? AND quality='ok'
        ORDER BY published_at DESC,id""",(scenario,TODAY,*kinds,earliest,window['current'][-1],as_of,as_of))
    available={}
    for raw in snapshots:
        item=_snapshot_item(raw,window,minute,store_region)
        if item['until_day']>=window['current'][0]:
            available.setdefault(item['kind'],[]).append(item)
    result={}
    for tool in tools:
        topic,label,topic_kinds=TOPICS[tool]
        seen=set()
        context=[]
        candidates=sorted((item for kind in topic_kinds for item in available.get(kind,())),
                          key=lambda item:item['id'])
        candidates.sort(key=lambda item:item['published_at'],reverse=True)
        for item in candidates:
            if item['kind']=='local':
                access=any(word in item['title'] for word in ('维护','施工','绕行','交通','通道'))
                if access!=(topic=='neighborhood'):
                    continue
            key=(item['day'],item['start_minute'],item['title'])
            if key in seen:
                continue
            seen.add(key)
            detailed=topic in detail_topics or item['region_match'] and item['time_relation']=='overlap'
            context.append(item if detailed else {k:v for k,v in item.items() if k!='fact'})
            if len(context)==4:
                break
        observations=[{**row,'source_topic':topic,'region_match':row['payload'].get('region',store_region)==store_region}
                      for row in observed if row['type'] in topic_kinds and row['type']!='local']
        status='observed' if observations else 'context_only' if context else 'missing'
        result[topic]={'topic':topic,'label':label,'status':status,'store_region':store_region,
                       'rows':observations,'context':context,
                       'source_refs':[r['id'] for r in observations+context],
                       'note':'发布与采集时间均受诊断时点约束；预报、排期、网络样本与竞品公开动作保留为背景。'}
    return result


def read_topic(connection, scenario, minute, period, tool):
    topic=TOPICS[tool][0]
    return read_topics(connection,scenario,minute,period,(tool,),detail_topics=(topic,))[topic]
