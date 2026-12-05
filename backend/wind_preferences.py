"""Saved wind sources, source refresh and bookmarks for the single-store demo."""
import hashlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

from .db import connect, dump

TZ = timezone(timedelta(hours=8))
DAILY_HOUR = 6
MAX_BYTES = 512*1024
MAX_SOURCES = 20

def stamp():
    return datetime.now(TZ).isoformat(timespec='seconds')

def next_daily_check(now=None):
    now=now or datetime.now(TZ)
    tomorrow=now+timedelta(days=1)
    return int(tomorrow.replace(hour=DAILY_HOUR,minute=0,second=0,microsecond=0).timestamp())


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS wind_sources(
        id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
        status TEXT NOT NULL, checked_at TEXT, last_error TEXT, due_at INTEGER NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS wind_entries(
        id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES wind_sources(id) ON DELETE CASCADE,
        first_seen TEXT NOT NULL, payload TEXT NOT NULL)""")
    c.execute("CREATE INDEX IF NOT EXISTS ix_wind_entries_source ON wind_entries(source_id,first_seen)")
    c.execute("""CREATE TABLE IF NOT EXISTS wind_favorites(
        id TEXT PRIMARY KEY, mode TEXT NOT NULL, saved_at TEXT NOT NULL, payload TEXT NOT NULL)""")
    if not c.execute("SELECT 1 FROM settings WHERE key='wind_source_daily_v2'").fetchone():
        now=datetime.now(TZ)
        boundary=now.replace(hour=DAILY_HOUR,minute=0,second=0,microsecond=0)
        c.execute("""UPDATE wind_sources SET due_at=CASE WHEN substr(checked_at,1,10)=? THEN ? ELSE ? END
                     WHERE status IN ('ok','error')""",
                  (now.date().isoformat(),next_daily_check(now),int(boundary.timestamp())))
        c.execute("INSERT INTO settings VALUES('wind_source_daily_v2','true')")


def clean_url(raw):
    raw = str(raw or '').strip()
    if len(raw)>900 or any(ch.isspace() or ord(ch)<32 for ch in raw) or '\\' in raw:
        raise ValueError('请填写有效的公开 HTTPS 网页或 RSS 地址')
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or '').rstrip('.').lower().encode('idna').decode('ascii')
        valid = (parsed.scheme=='https' and parsed.port in (None,443) and parsed.username is None and
                 parsed.password is None and len(host)<=253 and '.' in host and
                 re.fullmatch(r'[a-z0-9.-]+',host) and
                 not host.endswith(('.localhost','.local','.internal','.test','.invalid','.onion')))
        if not valid:
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            path=quote(parsed.path or '/',safe="/%:@!$&'()*+,;=~")
            query=quote(parsed.query,safe="/%:@!$&'()*+,;=~?")
            return urlunsplit(('https',host,path,query,''))
    except (ValueError,UnicodeError):
        pass
    raise ValueError('请填写可公开访问的 HTTPS 域名地址，不支持内网、IP 地址或登录链接')


def add_source(c, raw_url, name=''):
    url = clean_url(raw_url)
    name = str(name or '').strip()[:70] or urlsplit(url).hostname
    known = c.execute('SELECT * FROM wind_sources WHERE url=?',(url,)).fetchone()
    if known:
        if known['name']!=name and name!=urlsplit(url).hostname:
            c.execute('UPDATE wind_sources SET name=? WHERE id=?',(name,known['id']))
        return source_by_id(c,known['id'])
    if c.execute('SELECT count(*) FROM wind_sources').fetchone()[0]>=MAX_SOURCES:
        raise ValueError('最多关注20个来源，请先移除不再关注的来源')
    source_id = 'source:'+hashlib.sha256(url.encode()).hexdigest()[:16]
    c.execute("INSERT INTO wind_sources VALUES(?,?,?,'queued',NULL,NULL,?)",
              (source_id,url,name,int(time.time())))
    return source_by_id(c,source_id)


def source_by_id(c, source_id):
    row=c.execute('SELECT * FROM wind_sources WHERE id=?',(source_id,)).fetchone()
    if not row:
        raise ValueError('找不到该信息源')
    return dict(row)


def sources(c):
    return [dict(row) for row in c.execute('SELECT * FROM wind_sources ORDER BY rowid DESC')]


def edit_source(c, data):
    action=data.get('action','add')
    if action=='add':
        return add_source(c,data.get('url'),data.get('name'))
    row=source_by_id(c,data.get('id'))
    if action=='remove':
        c.execute('DELETE FROM wind_sources WHERE id=?',(row['id'],))
        return {'removed':row['id']}
    if action=='refresh':
        c.execute("UPDATE wind_sources SET due_at=?,status='queued',last_error=NULL WHERE id=?",
                  (int(time.time()),row['id']))
        return source_by_id(c,row['id'])
    raise ValueError('未知的来源操作')


def _public_address(host):
    addresses = socket.getaddrinfo(host,443,type=socket.SOCK_STREAM)
    resolved = [ipaddress.ip_address(item[4][0]) for item in addresses]
    if not resolved or any(not ip.is_global or ip.is_multicast or ip.is_reserved or
                           (isinstance(ip,ipaddress.IPv6Address) and
                            (ip.ipv4_mapped is not None or ip.sixtofour is not None or ip.teredo is not None))
                           for ip in resolved):
        raise ValueError('这个地址未解析到可公开访问的网络')
    return str(next((ip for ip in resolved if ip.version==4),resolved[0]))


class _PinnedConnection(http.client.HTTPSConnection):
    def __init__(self, host, ip):
        super().__init__(host,443,timeout=5)
        self.ip=ip

    def connect(self):
        plain=socket.create_connection((self.ip,443),timeout=self.timeout)
        try:
            self.sock=self._context.wrap_socket(plain,server_hostname=self.host)
        except Exception:
            plain.close()
            raise


def _fetch(url):
    for _ in range(4):
        url=clean_url(url)
        parts=urlsplit(url)
        path=urlunsplit(('','',parts.path,parts.query,''))
        connection=_PinnedConnection(parts.hostname,_public_address(parts.hostname))
        try:
            connection.request('GET',path,headers={'User-Agent':'TeaStoreWind/1.0',
                'Accept':'application/rss+xml, application/atom+xml, text/html, application/xml;q=0.8'})
            response=connection.getresponse()
            if response.status in (301,302,303,307,308):
                location=response.getheader('Location')
                if not location:
                    raise ValueError('来源的跳转地址不可用')
                url=urljoin(url,location)
                continue
            if response.status!=200:
                raise ValueError(f'来源返回 HTTP {response.status}')
            media=response.headers.get_content_type()
            if media not in {'text/html','application/xhtml+xml','text/xml','application/xml','application/rss+xml','application/atom+xml'}:
                raise ValueError('目前支持 HTML 网页和 RSS / Atom')
            if response.getheader('Content-Encoding','identity').lower()!='identity':
                raise ValueError('来源网络编码暂不可处理')
            data=response.read(MAX_BYTES+1)
            if len(data)>MAX_BYTES:
                raise ValueError('页面体积过大，请试用该站的 RSS 地址')
            charset=response.headers.get_content_charset() or 'utf-8-sig'
            try:
                return url,media,data.decode(charset)
            except (UnicodeError,LookupError):
                return url,media,data.decode('utf-8-sig',errors='replace')
        finally:
            connection.close()
    raise ValueError('来源重定向次数过多')


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_title=False
        self.title=[]
        self.meta={}
        self.feed_url=None

    def handle_starttag(self, tag, attrs):
        data=dict(attrs)
        if tag=='title':
            self.in_title=True
        if tag=='meta':
            key=(data.get('property') or data.get('name') or '').lower()
            if key in ('og:title','og:description','description') and data.get('content'):
                self.meta.setdefault(key,data['content'])
        if tag=='link' and 'alternate' in (data.get('rel') or '').lower().split() and not self.feed_url:
            if data.get('type') in ('application/rss+xml','application/atom+xml'):
                self.feed_url=data.get('href')

    def handle_endtag(self, tag):
        if tag=='title':
            self.in_title=False

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)


class _PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.pieces=[]
        self.skip=None

    def handle_starttag(self, tag, attrs):
        if tag in ('script','style'):
            self.skip=tag

    def handle_endtag(self, tag):
        if tag==self.skip:
            self.skip=None

    def handle_data(self, data):
        if not self.skip:
            self.pieces.append(data)


def _text(value, limit):
    parser=_PlainText()
    parser.feed(value or '')
    return ' '.join(' '.join(parser.pieces).split())[:limit]


def _published(value):
    if not value:
        return None
    try:
        dt=datetime.fromisoformat(value)
    except ValueError:
        try:
            dt=parsedate_to_datetime(value)
        except (ValueError,TypeError,OverflowError):
            return None
    if not dt:
        return None
    return dt.replace(tzinfo=dt.tzinfo or timezone.utc).astimezone(TZ).isoformat(timespec='seconds')


def _read_entries(url, media, text, *, limit=10, rss_only=False):
    if media in ('text/html','application/xhtml+xml') and not re.match(r'\s*<\?xml',text):
        if rss_only:
            raise ValueError('新闻来源未返回 RSS')
        page=_Page()
        page.feed(text)
        label=page.meta.get('og:title') or ' '.join(page.title)
        excerpt=page.meta.get('og:description') or page.meta.get('description')
        if not label and not excerpt and not page.feed_url:
            raise ValueError('网页没有可读取的标题或摘要，建议改用 RSS')
        return [{'title':_text(label,140) or urlsplit(url).hostname,'summary':_text(excerpt,350),'url':url}],page.feed_url
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)',text,re.I):
        raise ValueError('该 RSS 声明了暂不支持的文档类型')
    try:
        root=ElementTree.fromstring(text)
    except ElementTree.ParseError:
        raise ValueError('来源格式无法解析，请核对 RSS 地址') from None
    entries=[]
    for node in root.iter():
        if node.tag.rsplit('}',1)[-1] not in ('entry','item'):
            continue
        fields={}
        for child in node:
            name=child.tag.rsplit('}',1)[-1]
            if name=='link':
                if child.get('rel','alternate')!='alternate':
                    continue
                content=child.get('href') or child.text
            else:
                content=' '.join(child.itertext())
            fields.setdefault(name,content)
        title=_text(fields.get('title'),140)
        if not title:
            continue
        try:
            link=clean_url(urljoin(url,fields.get('link') or url))
        except ValueError:
            link=url
        entries.append({'title':title,'summary':_text(fields.get('summary') or fields.get('description'),350),
                        'url':link,'key':_text(fields.get('guid') or fields.get('id'),240),
                        'publisher':_text(fields.get('source'),90),
                        'published_at':_published(fields.get('pubDate') or fields.get('published') or fields.get('updated'))})
        if len(entries)>=limit:
            break
    if not entries and (not rss_only or root.tag.rsplit('}',1)[-1] not in ('rss','feed','RDF')):
        raise ValueError('该来源暂无可读取的信息条目')
    return entries,None


def collect(url):
    final_url,media,text=_fetch(url)
    rows,feed=_read_entries(final_url,media,text)
    if feed:
        try:
            rss_url,media,text=_fetch(urljoin(final_url,feed))
            fresh,_=_read_entries(rss_url,media,text)
            return fresh
        except (ValueError,OSError,http.client.HTTPException):
            pass
    return rows


def _entry(source, row, at):
    fingerprint=row.get('key') or row['url']+'|'+row['title']+'|'+row['summary']
    item_id='followed:'+hashlib.sha256((source['id']+'|'+fingerprint).encode()).hexdigest()[:22]
    published=row.get('published_at')
    day=published[:10] if published else at[:10]
    return {'id':item_id,'kind':'followed','origin':'public','status':'unverified','status_label':'已关注来源',
            'phase':'past','title':row['title'],'fact':row['summary'] or '可打开原文阅读。',
            'source':source['name'],'source_url':row['url'],'region':urlsplit(source['url']).hostname,
            'published_at':published,'available_at':at,'day':day,'until_day':day,
            'sample_scope':'关注网页的标题与摘要','limits':'网页摘要为原来源内容，门店经营影响需要独立核验。',
            'advice':'先打开原文核对时效与适用对象，再决定是否纳入经营计划。',
            'check':'原文日期、适用范围和对应的门店指标'}


def refresh_one(fetch=None):
    fetch=fetch or collect
    now=int(time.time())
    with connect() as c:
        row=c.execute('SELECT * FROM wind_sources WHERE due_at<=? ORDER BY due_at,id LIMIT 1',(now,)).fetchone()
        if not row:
            return False
        source=dict(row)
        c.execute("UPDATE wind_sources SET due_at=?,status='loading' WHERE id=?",(now+60,source['id']))
    at=stamp()
    try:
        rows=fetch(source['url'])
        entries=[_entry(source,row,at) for row in rows]
        status,error='ok',None
    except ssl.SSLCertVerificationError:
        entries=[]
        status,error='error','来源的 HTTPS 证书未通过验证'
    except (OSError,http.client.HTTPException):
        entries=[]
        status,error='error','暂时无法连接到该来源'
    except ValueError as exc:
        entries=[]
        status,error='error',str(exc)[:130]
    with connect() as c:
        if not c.execute('SELECT 1 FROM wind_sources WHERE id=?',(source['id'],)).fetchone():
            return True
        for item in entries:
            c.execute('''INSERT INTO wind_entries VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE
                         SET payload=json_set(excluded.payload,'$.available_at',wind_entries.first_seen)''',
                      (item['id'],source['id'],at,dump(item)))
        c.execute("""DELETE FROM wind_entries WHERE source_id=? AND id NOT IN
                    (SELECT id FROM wind_entries WHERE source_id=? ORDER BY rowid DESC LIMIT 35)""",
                  (source['id'],source['id']))
        c.execute("""UPDATE wind_sources SET status=?,checked_at=?,last_error=?,due_at=?
            WHERE id=? AND status='loading'""",(status,at,error,next_daily_check(),source['id']))
    return True


def worker(stop):
    while not stop.wait(3):
        try:
            refresh_one()
        except Exception:
            # A scheduling or database failure leaves the source eligible after its short lease.
            import traceback
            traceback.print_exc()


def followed(c, item_id=None, days=30):
    if item_id:
        row=c.execute('SELECT payload FROM wind_entries WHERE id=?',(item_id,)).fetchone()
        return json.loads(row[0]) if row else None
    lower=(datetime.now(TZ)-timedelta(days=days)).isoformat(timespec='seconds')
    return [json.loads(row[0]) for row in c.execute(
        'SELECT payload FROM wind_entries WHERE first_seen>=? ORDER BY rowid DESC LIMIT 50',(lower,))]


def favorites(c,mode):
    return [json.loads(row[0]) for row in c.execute(
        'SELECT payload FROM wind_favorites WHERE mode=? ORDER BY saved_at DESC,rowid DESC',(mode,))]


def favorite(c,scenario,minute,data):
    from .external_feed import find_item,find_public_item
    from .wind_daily import discovered
    mode=data.get('mode')
    if mode not in ('public','simulated'):
        raise ValueError('未知的信息来源模式')
    item_id=str(data.get('id') or '')
    if data.get('saved') is False:
        c.execute('DELETE FROM wind_favorites WHERE id=? AND mode=?',(item_id,mode))
        return {'saved':False}
    if data.get('saved') is not True:
        raise ValueError('请选择是否收藏')
    item=followed(c,item_id) if item_id.startswith('followed:') else (
        find_public_item(item_id) if item_id.startswith('public:') else
        discovered(c,item_id) if item_id.startswith('news:') else find_item(c,scenario,minute,item_id))
    if item is None or (item.get('origin')=='public')!=(mode=='public'):
        raise ValueError('找不到当前信息')
    c.execute('INSERT OR IGNORE INTO wind_favorites VALUES(?,?,?,?)',(item_id,mode,stamp(),dump(item)))
    return {'saved':True,'item':item}
