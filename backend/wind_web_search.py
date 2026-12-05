"""Read source metadata from the Bailian web search tool."""
import json
import os
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from . import bailian, wind_preferences

MODEL = 'qwen-flash'
MAX_RESULTS = 10


def _parse_sources(payload):
    search = (payload.get('output') or {}).get('search_info') or {}
    rows = []
    seen = set()
    for result in search.get('search_results') or []:
        if not isinstance(result, dict):
            continue
        title = wind_preferences._text(result.get('title'), 140)
        try:
            url = wind_preferences.clean_url(result.get('url'))
        except ValueError:
            continue
        if not title or url in seen:
            continue
        seen.add(url)
        rows.append({'url':url, 'title':title, 'publisher':wind_preferences._text(result.get('site_name'),90),
                     'summary':wind_preferences._text(result.get('snippet'),350),
                     'published_at':wind_preferences._published(result.get('published_at'))})
        if len(rows) == MAX_RESULTS:
            break
    return rows


def search(query):
    config = bailian.configuration()
    base = urlsplit(config['base_url'])
    if not config['configured'] or base.scheme != 'https' or not base.hostname or \
            not base.hostname.endswith(('.aliyuncs.com', '.aliyun.com')) or base.username is not None:
        return []
    target = f'https://{base.netloc}/api/v1/services/aigc/text-generation/generation'
    request = Request(target, data=json.dumps({
        'model':MODEL,
        'input':{'messages':[{'role':'system','content':'检索用户给出的公开网页关键词。只做联网查找，回复控制在一句。'},
                             {'role':'user','content':query}]},
        'parameters':{'enable_search':True,'enable_thinking':False,'result_format':'message',
                      'max_tokens':128,'incremental_output':True,
                      'search_options':{'search_strategy':'turbo','forced_search':True,
                                        'enable_source':True,'prepend_search_result':True}},
    },ensure_ascii=False).encode(), headers={
        'Authorization':'Bearer '+os.environ['DASHSCOPE_API_KEY'],
        'Content-Type':'application/json',
        'X-DashScope-SSE':'enable',
    }, method='POST')
    try:
        with urlopen(request,timeout=12) as response:
            if response.headers.get_content_type() != 'text/event-stream':
                return _parse_sources(json.load(response))
            for line in response:
                if not line.startswith(b'data:'):
                    continue
                block = line[5:].strip()
                if block == b'[DONE]':
                    break
                rows = _parse_sources(json.loads(block))
                if rows:
                    return rows
    except (URLError,OSError,ValueError,TypeError,AttributeError):
        return []
    return []
