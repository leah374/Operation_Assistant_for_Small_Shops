"""One public wind edition per Shanghai business day, with optional user additions."""
import hashlib
import http.client
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache
from html.parser import HTMLParser
from time import time
from urllib.parse import urljoin, urlsplit

from .db import connect, dump, set_setting
from .external_feed import briefing, find_item, find_public_item, public_briefing
from . import wind_preferences as sources
from . import wind_web_search

KEY = 'wind_sections_v1'
DEFAULTS = (
    ('nearby','周边动态','校园公告、出行、活动与周边商业','清华大学 周边 校园',('local',),6),
    ('brands','品牌与竞品','茶饮品牌上新、联名、渠道与门店动态','茶饮 上新 联名',('competitor',),6),
    ('customers','消费与客群','消费数据、人群和场景变化','现制茶饮 消费 趋势',('consumption','audience'),5),
    ('trending','热点与内容','与餐饮门店相关的话题和内容热度','茶饮 热门 新品',('hotspot',),4),
    ('supply','供应链与商业','原料、包材和商业经营动态','茶饮 乳制品 原料 行情',('supply',),5),
    ('followed','关注来源','我添加的网页和订阅','',('followed',),10),
)
PRESETS = {key: kinds for key, _, _, _, kinds, _ in DEFAULTS}
FETCH_LIMIT = 10
PUBLIC_NEWS = (
    ('中国新闻网 · 财经','https://www.chinanews.com.cn/rss/finance.xml'),
    ('中国新闻网 · 社会','https://www.chinanews.com.cn/rss/society.xml'),
    ('中国新闻网 · 滚动','https://www.chinanews.com.cn/rss/scroll-news.xml'),
)


def migrate(c):
    c.execute('''CREATE TABLE IF NOT EXISTS wind_daily_runs(
        day TEXT PRIMARY KEY, started_at TEXT NOT NULL, completed_at TEXT,
        status TEXT NOT NULL, details TEXT NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS wind_discovered(
        id TEXT PRIMARY KEY, discovered_at TEXT NOT NULL, payload TEXT NOT NULL)''')
    c.execute('''CREATE TABLE IF NOT EXISTS wind_daily_entries(
        day TEXT NOT NULL, section_id TEXT NOT NULL, item_id TEXT NOT NULL,
        position INTEGER NOT NULL, PRIMARY KEY(day,section_id,item_id))''')
    c.execute('''CREATE TABLE IF NOT EXISTS wind_daily_pins(
        day TEXT NOT NULL, mode TEXT NOT NULL, item_id TEXT NOT NULL, section_id TEXT NOT NULL,
        payload TEXT NOT NULL, PRIMARY KEY(day,mode,item_id))''')
    c.execute('''CREATE TABLE IF NOT EXISTS wind_search_cache(
        query TEXT PRIMARY KEY, checked_at TEXT NOT NULL, item_ids TEXT NOT NULL)''')
    c.execute("DELETE FROM wind_daily_entries WHERE day IN (SELECT day FROM wind_daily_runs WHERE json_extract(details,'$.coverage_day') IS NULL)")
    c.execute("DELETE FROM wind_daily_runs WHERE json_extract(details,'$.coverage_day') IS NULL")


def today():
    return datetime.now(sources.TZ).date().isoformat()


def settings(c):
    row=c.execute('SELECT value FROM settings WHERE key=?',(KEY,)).fetchone()
    if row:
        record = json.loads(row[0])
        if not any(section['title']=='周边动态' for section in record['sections']):
            for section in record['sections']:
                if section['id']=='nearby' and section['title']=='周边要闻':
                    section['title']='周边动态'
        return record
    return {'revision':0,'sections':[{'id':key,'title':title,'need':need,'query':query,
                'limit':limit,'enabled':True} for key,title,need,query,_kinds,limit in DEFAULTS]}


def save_settings(c,data):
    current=settings(c)
    if type(data.get('revision')) is not int or data['revision']!=current['revision']:
        raise ValueError('配置已更新，请重新打开板块配置')
    rows=data.get('sections')
    if not isinstance(rows,list) or not 1<=len(rows)<=12:
        raise ValueError('请保留 1–12 个板块')
    ids,titles,sections=set(),set(),[]
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError('板块格式无效')
        ident=str(row.get('id') or '')
        title=str(row.get('title') or '').strip()
        need=str(row.get('need') or '').strip()
        query=str(row.get('query') or '').strip()
        limit=row.get('limit')
        if (ident not in PRESETS and not re.fullmatch(r'custom-[a-z0-9-]{1,48}',ident)
            or ident in ids or not 1<=len(title)<=22 or title in titles or len(need)>160 or len(query)>100
            or type(limit) is not int or not 1<=limit<=15 or type(row.get('enabled')) is not bool):
            raise ValueError('标题需唯一，条数为 1–15，且请检查板块字段')
        if ident not in PRESETS and not query:
            raise ValueError(f'请为「{title}」设置搜索词')
        ids.add(ident)
        titles.add(title)
        sections.append({'id':ident,'title':title,'need':need,'query':query,'limit':limit,'enabled':row['enabled']})
    record={'revision':current['revision']+1,'sections':sections}
    set_setting(c,KEY,dump(record))
    return record


def _tokens(query):
    return [part.casefold() for part in re.split(r'[\s、，,；;。！？|]+',query) if part]


def _relevance(item, terms):
    title=item['title'].casefold()
    doc=' '.join(str(item.get(key,'')) for key in ('fact','source','region','sample_scope')).casefold()
    return sum(4 if key in title else 1 if key in doc else 0 for key in terms)


def _read_news(source,url):
    final,media,body=sources._fetch(url)
    rows,_=sources._read_entries(final,media,body,rss_only=True,limit=120)
    return [_news_item(source,row) for row in rows if row['url']!=final]


def _news_item(source,row):
    link=row['url']
    ident=hashlib.sha256(link.encode()).hexdigest()[:22]
    stamp=row.get('published_at')
    at=sources.stamp()
    day=stamp[:10] if stamp else at[:10]
    return {'id':'news:'+ident,'kind':'news','origin':'public','status':'unverified',
            'status_label':'公开报道线索','phase':'past','title':row['title'],
            'fact':row.get('summary') or '打开来源查看完整报道。',
            'source':row.get('publisher') or source or urlsplit(link).hostname,
            'source_url':link,'region':'公开检索','published_at':stamp,'available_at':at,
            'day':day,'until_day':day,'sample_scope':'公开报道索引',
            'limits':'请核对原文、发布时间和适用门店。',
            'advice':'先确认消息的适用范围，再讨论可借鉴的经营做法。',
            'check':'核对原文、时间和经营范围'}


class _ArchiveLinks(HTMLParser):
    def __init__(self,url,day):
        super().__init__()
        self.url=url
        self.path=re.compile(r'/[a-z]+/(?:shipin/cns/)?'+day[:4]+'/'+day[5:]+r'/news?\d+\.shtml')
        self.article_path=re.compile(r'/[a-z]+/'+day[:4]+'/'+day[5:]+r'/\d+\.shtml')
        self.link=None
        self.label=[]
        self.items=[]
        self.day=day

    def handle_starttag(self,tag,attrs):
        if tag!='a':
            return
        link=urljoin(self.url,dict(attrs).get('href') or '')
        parsed=urlsplit(link)
        if parsed.hostname!='www.chinanews.com.cn' or not (
                self.article_path.fullmatch(parsed.path) or self.path.fullmatch(parsed.path)):
            return
        self.link='https://'+parsed.hostname+parsed.path
        self.label=[]

    def handle_data(self,data):
        if self.link:
            self.label.append(data)

    def handle_endtag(self,tag):
        if tag=='a' and self.link:
            title=' '.join(''.join(self.label).split())[:140]
            if title:
                row={'title':title,'url':self.link,'published_at':self.day}
                self.items.append(_news_item('中国新闻网',row))
            self.link=None


def _archive(day):
    when=date.fromisoformat(day)
    target=f'https://www.chinanews.com.cn/scroll-news/{when:%Y/%m%d}/news.shtml'
    try:
        url,_media,body=sources._fetch(target)
        parser=_ArchiveLinks(url,day)
        parser.feed(body)
        return parser.items,bool(parser.items)
    except (OSError,ValueError,http.client.HTTPException):
        return [],False


def _try_news(source_url):
    try:
        return _read_news(*source_url), True
    except (OSError,ValueError,http.client.HTTPException):
        return [], False


@lru_cache(maxsize=2)
def _news_catalog(_slot):
    with ThreadPoolExecutor(max_workers=len(PUBLIC_NEWS)) as workers:
        editions=list(workers.map(_try_news,PUBLIC_NEWS))
    return _unique(item for items,_ in editions for item in items), any(ok for _,ok in editions)


def _public_lookup(query):
    rows=wind_web_search.search(query)
    if rows:
        return [_news_item('',row) for row in rows], 'ok', 'bailian_web_search'
    catalog,catalog_ok=_news_catalog(int(time()//300))
    terms=_tokens(query)
    items=[item for item in catalog if _relevance(item,terms)]
    items.sort(key=lambda item:(_relevance(item,terms),item.get('published_at') or ''),reverse=True)
    return items[:FETCH_LIMIT], 'sources_only' if catalog_ok else 'unavailable', None


def _published_on(item, day):
    return (item.get('published_at') or '')[:10]==day


def _rss_edition(section,catalog,coverage_day):
    terms=_tokens(section['query'])
    preferences=_tokens(section['need'])
    items=[item for item in catalog if _published_on(item,coverage_day) and _relevance(item,terms)]
    return sorted(items,key=lambda item:(_relevance(item,terms),_relevance(item,preferences)),reverse=True)[:FETCH_LIMIT]


def _store_items(c,items):
    c.executemany('''INSERT INTO wind_discovered VALUES(?,?,?) ON CONFLICT(id) DO UPDATE
                     SET payload=excluded.payload''',
                  [(item['id'],item['available_at'],dump(item)) for item in items])


def discovered(c,item_id):
    row=c.execute('SELECT payload FROM wind_discovered WHERE id=?',(item_id,)).fetchone()
    return json.loads(row[0]) if row else None


def pin_day(mode):
    if mode=='public':
        return today()
    from .db import TODAY
    return TODAY


def feed_key(mode,scenario):
    return 'public' if mode=='public' else 'replay:'+scenario


def _section_entries(c, day, *, newest=False):
    if newest:
        row=c.execute("""SELECT day FROM wind_daily_runs WHERE day<=? AND status='ok'
                         AND json_extract(details,'$.coverage_day') IS NOT NULL
                         ORDER BY day DESC LIMIT 1""",(day,)).fetchone()
        if row:
            day=row[0]
        else:
            return []
    return [(row['section_id'],json.loads(row['payload'])) for row in c.execute(
        '''SELECT e.section_id,d.payload FROM wind_daily_entries e
           JOIN wind_discovered d ON d.id=e.item_id WHERE e.day=? ORDER BY e.position''',(day,))]


def _visible_pins(c,mode,scenario):
    return [(row['section_id'],json.loads(row['payload'])) for row in c.execute(
        'SELECT section_id,payload FROM wind_daily_pins WHERE day=? AND mode=? ORDER BY rowid DESC',
        (pin_day(mode),feed_key(mode,scenario)))]


def feed(c,mode,scenario,minute,days):
    day=pin_day(mode)
    config=settings(c)
    run=None
    if mode=='public':
        base=public_briefing(days,display_day=day)
        pool=[item for item in base['items'] if (item.get('published_at') or '')[:10]<day]
        pool.extend(sources.followed(c,days=days))
        row=c.execute('SELECT * FROM wind_daily_runs WHERE day=?',(day,)).fetchone()
        run={**dict(row),'details':json.loads(row['details'])} if row else None
    else:
        base=briefing(c,scenario,minute,days)
        pool=base['items']
    pins=_visible_pins(c,mode,scenario)
    seen=set()
    reserved={item['id'] for section_id,item in pins
              if any(section['id']==section_id and section['enabled'] for section in config['sections'])}
    result=[]
    for section in config['sections']:
        if not section['enabled']:
            continue
        sid=section['id']
        kinds=PRESETS.get(sid,())
        terms=_tokens(section['query'])
        preferences=_tokens(section['need'])
        matching=[item for item in pool if item['kind'] in kinds or
                  sid not in PRESETS and _relevance(item,terms)>0]
        matching.sort(key=lambda item:(_relevance(item,terms),_relevance(item,preferences)),reverse=True)
        candidates=[item for owner,item in pins if owner==sid]+[
            item for item in matching if item['id'] not in reserved]
        items=[]
        references=[]
        for item in candidates:
            identity=item.get('source_url') or item['id']
            if identity in seen:
                continue
            placement=('pinned' if item['id'] in reserved else
                       'followed' if item['kind']=='followed' else
                       'reference' if mode=='public' else None)
            if len(items)<section['limit']:
                seen.add(identity)
                items.append({**item,'wind_placement':placement} if placement else item)
            elif placement=='reference' and item['id'].startswith('public:') and item['kind'] in kinds:
                seen.add(identity)
                references.append({**item,'wind_placement':placement})
        if items or sid not in PRESETS:
            result.append({'id':sid,'title':section['title'],'items':items,'references':references})
    return {**base,'day':day,'sections':result,'items':[item for section in result for item in section['items']],
            'edition':run,'config_sections':config['sections'],'pinned_ids':[item['id'] for _,item in pins],
            'favorites':sources.favorites(c,mode)}


def _local_search(c, query, scenario, minute, mode):
    if mode=='simulated':
        pool=briefing(c,scenario,minute,30)['items']
    else:
        pool=public_briefing(30,display_day=today())['items']+sources.followed(c,days=30)
        pool += [item for _,item in _section_entries(c,today(),newest=True)]
        pool += [item for _,item in _visible_pins(c,mode,scenario)]
    terms=_tokens(query)
    results=sorted(((score,item) for item in pool if (score:=_relevance(item,terms))),
                   key=lambda pair:pair[0],reverse=True)
    return _unique(item for _,item in results)[:FETCH_LIMIT]


def _unique(items):
    output=[]
    seen=set()
    for item in items:
        key=item.get('source_url') or item['id']
        if key not in seen:
            seen.add(key)
            output.append(item)
    return output


def lookup(query,scenario,minute,mode,fetch=None):
    query=str(query or '').strip()
    if mode not in ('public','simulated') or not 2<=len(query)<=100:
        raise ValueError('请输入 2–100 字的搜索词')
    key=' '.join(_tokens(query))
    if not key:
        raise ValueError('请输入可搜索的关键词')
    with connect() as c:
        local=_local_search(c,query,scenario,minute,mode)
        cached=c.execute('SELECT * FROM wind_search_cache WHERE query=?',(key,)).fetchone()
        if mode=='public' and cached:
            payload=json.loads(cached['item_ids'])
            age=datetime.now(sources.TZ)-datetime.fromisoformat(cached['checked_at'])
            if isinstance(payload,dict) and payload.get('provider')=='bailian_web_search' and age<timedelta(minutes=12):
                remote=[item for ident in payload['ids'] if (item:=discovered(c,ident))]
                return {'query':query,'status':payload['status'],
                        'provider':payload['provider'],'items':_unique([*remote,*local])[:FETCH_LIMIT]}
    if mode=='simulated':
        return {'query':query,'status':'local_only','items':local}
    remote,status,provider=(fetch(query),'ok','bailian_web_search') if fetch else _public_lookup(query)
    if remote or status=='ok':
        with connect() as c:
            _store_items(c,remote)
            if provider:
                c.execute('INSERT OR REPLACE INTO wind_search_cache VALUES(?,?,?)',
                          (key,sources.stamp(),dump({'ids':[item['id'] for item in remote],
                                                    'status':status,'provider':provider})))
    return {'query':query,'status':status,'provider':provider,'items':_unique([*remote,*local])[:FETCH_LIMIT]}


def set_pin(c,scenario,minute,data):
    mode=data.get('mode')
    if mode not in ('public','simulated'):
        raise ValueError('资料范围无效')
    day,namespace=pin_day(mode),feed_key(mode,scenario)
    ident=str(data.get('id') or '')
    if data.get('pinned') is False:
        c.execute('DELETE FROM wind_daily_pins WHERE day=? AND mode=? AND item_id=?',(day,namespace,ident))
        return {'pinned':False}
    section_id=data.get('section_id')
    if not any(row['id']==section_id and row['enabled'] for row in settings(c)['sections']):
        raise ValueError('请先选择一个已启用的板块')
    if mode=='simulated':
        item=find_item(c,scenario,minute,ident)
    else:
        item=find_public_item(ident) or sources.followed(c,ident) or discovered(c,ident)
    if not item:
        raise ValueError('未找到这条来源')
    c.execute('''INSERT INTO wind_daily_pins VALUES(?,?,?,?,?) ON CONFLICT(day,mode,item_id)
                 DO UPDATE SET section_id=excluded.section_id,payload=excluded.payload''',
              (day,namespace,ident,section_id,dump(item)))
    return {'pinned':True,'section_id':section_id}


def run_due(now=None,fetch=None):
    now=now or datetime.now(sources.TZ)
    if now.hour<sources.DAILY_HOUR:
        return False
    day=now.date().isoformat()
    coverage_day=(now.date()-timedelta(days=1)).isoformat()
    started=now.isoformat()
    stale=(now-timedelta(minutes=15)).isoformat()
    details={'coverage_day':coverage_day}
    with connect() as c:
        config=settings(c)
        lease=c.execute("""INSERT INTO wind_daily_runs VALUES(?,?,NULL,'running',?)
            ON CONFLICT(day) DO UPDATE SET started_at=excluded.started_at,details=excluded.details,
                                            status='running',completed_at=NULL
            WHERE json_extract(wind_daily_runs.details,'$.coverage_day') IS NULL
                  OR (wind_daily_runs.status='running' AND wind_daily_runs.started_at<?)""",
            (day,started,dump(details),stale))
        if lease.rowcount!=1:
            return False
        c.execute('DELETE FROM wind_daily_entries WHERE day=?',(day,))
    sections=[row for row in config['sections'] if row['enabled'] and row['query']]
    try:
        catalog,ok=[],True
        if sections and not fetch:
            with ThreadPoolExecutor(max_workers=2) as workers:
                rss=workers.submit(_news_catalog,int(time()//300))
                archive=workers.submit(_archive,coverage_day)
                rss_items,rss_ok=rss.result()
                archive_items,archive_ok=archive.result()
            catalog=_unique([*rss_items,*archive_items])
            ok=rss_ok or archive_ok
        results={}
        for row in sections:
            if fetch:
                recalled=fetch(row['query'])
            else:
                recalled=catalog
            results[row['id']]=_rss_edition(row,recalled,coverage_day)
        with connect() as c:
            if not c.execute('SELECT 1 FROM wind_daily_runs WHERE day=? AND started_at=?',(day,started)).fetchone():
                return False
            for section_id,items in results.items():
                _store_items(c,items)
                c.executemany('INSERT OR IGNORE INTO wind_daily_entries VALUES(?,?,?,?)',
                              [(day,section_id,item['id'],i) for i,item in enumerate(items)])
            details['matched_count']=len({item['id'] for items in results.values() for item in items})
            c.execute('UPDATE wind_daily_runs SET completed_at=?,status=?,details=? WHERE day=? AND started_at=?',
                      (sources.stamp(),'ok' if ok else 'unavailable',dump(details),day,started))
    except Exception:
        with connect() as c:
            c.execute("UPDATE wind_daily_runs SET completed_at=?,status='unavailable' WHERE day=? AND started_at=?",
                      (sources.stamp(),day,started))
        raise
    return True


def worker(stop):
    while not stop.wait(3):
        try:
            run_due()
        except Exception:
            import traceback
            traceback.print_exc()
