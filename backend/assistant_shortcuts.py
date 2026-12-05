"""Store-level shortcuts for the two assistant workspaces."""
import json
from uuid import uuid4

from .db import dump, set_setting
from .wind_advice import TOPICS


_BOARD = (
    ('daily','今日晚报','daily','帮我整理今日晚报','today'),
    ('week','近7天归因','diagnose','分析近7天销售额变化，并给我下一步建议','week'),
    ('sales','查今日销售额','fact_query','今天全店净销售额是多少？','today'),
    ('fact','补充现场','open:fact','',None),
    ('daily-settings','简报设置','open:daily-settings','',None),
)
_WIND = {
    'new_product':'帮我设计一款适合本店小批试卖的新品',
    'competitor':'一起比较周边竞品和头部品牌的动作，给我一份应对方案',
    'promotion':'帮我规划下一轮优惠活动，想先小范围试试',
    'supplier':'帮我做一个原料或包材供应商比选方案',
}
_LIMIT = 24


def _key(view):
    if view not in ('board','wind'):
        raise ValueError('未知的常用功能工作区')
    return 'assistant_shortcuts_'+view


def _defaults(view):
    rows = _BOARD if view=='board' else (
        (topic,TOPICS[topic]['title'],'skill:'+topic,prompt,None) for topic,prompt in _WIND.items())
    return [{'id':key,'title':title,'route':route,'prompt':prompt,'period':period,
             'visible':True,'builtin':True} for key,title,route,prompt,period in rows]


def _routes(view):
    routes = {'ask':'由助手判断'}
    if view=='board':
        routes.update({'fact_query':'查询经营数据','diagnose':'销售额归因','daily':'生成今日晚报'})
    else:
        routes.update({'skill:'+topic:config['title'] for topic,config in TOPICS.items()})
    return routes


def read(c,view):
    row=c.execute('SELECT value FROM settings WHERE key=?',(_key(view),)).fetchone()
    config=json.loads(row[0]) if row else {'revision':0,'items':_defaults(view)}
    return {**config,'view':view,'routes':_routes(view),'limit':_LIMIT}


def _find(items,key):
    for index,item in enumerate(items):
        if item['id']==key:
            return index
    raise ValueError('找不到这项功能，请重新打开管理页面')


def change(c,data):
    current=read(c,data.get('view'))
    items=current['items']
    if type(data.get('revision')) is not int or data['revision']!=current['revision']:
        raise ValueError('常用功能已在别处更新，请重新打开管理页面')
    action=data.get('action')
    key=data.get('id')
    index=_find(items,key) if key is not None else None
    if action=='save':
        if index is not None and items[index]['builtin']:
            raise ValueError('内置功能可以调整顺序或隐藏')
        title=data.get('title')
        prompt=data.get('prompt')
        route=data.get('route')
        if not isinstance(title,str) or not 1<=len(title.strip())<=20:
            raise ValueError('功能名称需为 1 至 20 个字符')
        if not isinstance(prompt,str) or not 1<=len(prompt.strip())<=1000:
            raise ValueError('请填写 1 至 1000 个字符的启动指令')
        if not isinstance(route,str) or route not in current['routes']:
            raise ValueError('请选择有效的执行方式')
        if any(index!=i and item['title']==title.strip() for i,item in enumerate(items)):
            raise ValueError('已有同名功能，请换个名称')
        item={'id':key or 'custom-'+uuid4().hex[:16],'title':title.strip(),'prompt':prompt.strip(),
              'route':route,'visible':items[index]['visible'] if index is not None else True,
              'builtin':False,'period':'today' if route=='daily' else None}
        if index is None:
            if len(items)>=_LIMIT:
                raise ValueError(f'每个工作区最多可保存 {_LIMIT} 项功能')
            items.insert(0,item)
        else:
            items[index]=item
    elif index is None:
        raise ValueError('请选择要管理的功能')
    elif action=='visibility':
        if type(data.get('visible')) is not bool:
            raise ValueError('请选择是否显示')
        items[index]['visible']=data['visible']
    elif action=='move':
        offset={'up':-1,'down':1}.get(data.get('direction'),0)
        target=index+offset
        if not offset or not 0<=target<len(items):
            raise ValueError('该功能已在列表边缘')
        items[index],items[target]=items[target],items[index]
    elif action=='remove' and not items[index]['builtin']:
        items.pop(index)
    else:
        raise ValueError('该功能不支持此操作')
    current['revision']+=1
    set_setting(c,_key(current['view']),dump({'revision':current['revision'],'items':items}))
    return current


def chat_request(c,scenario,data):
    from .external_feed import PUBLIC_SCOPE
    view=data.get('shortcut_view')
    if scenario==PUBLIC_SCOPE and view!='wind':
        raise ValueError('请在对应的工作区运行这项功能')
    items=read(c,view)['items']
    shortcut=items[_find(items,data['shortcut_id'])]
    route=shortcut['route']
    if not shortcut['visible'] or route.startswith('open:'):
        raise ValueError('这项常用功能当前无法在对话中启动')
    context={'wind_workspace':view=='wind'}
    if route.startswith('skill:'):
        context['wind_topic']=route.split(':',1)[1]
        route='wind_advice'
    return {**data,'text':shortcut['prompt'],'command':route,'period':shortcut['period'],
            'context':context,'shortcut_title':shortcut['title']}
