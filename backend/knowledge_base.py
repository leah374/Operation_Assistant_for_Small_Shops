"""Versioned long-form business library with independent BM25 and dense-vector recall."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from math import log
import json
import re

from .db import ROOT
from .knowledge_embeddings import EmbeddingsUnavailable, MODEL_ID, rank_similar

DIR = ROOT / 'data' / 'knowledge'
CATEGORIES = {'industry':'行业知识','operations':'经营知识','store':'门店知识'}
ANY = 'all'
CJK_WORD = re.compile(r'[\u3400-\u9fff]+|[a-z0-9]+',re.I)
STOP = set('的了啊吗呢呀着过和与及在是把也才就所由让已将而从这那为') | {'一下','请问','我们','什么','怎么','如何'}
PASSAGE_SIZE = 330
FUSION_K = 20


@dataclass(frozen=True)
class Passage:
    id: str
    article_id: str
    heading: str
    text: str


def _terms(text):
    terms=[]
    for match in CJK_WORD.findall(text.casefold()):
        if not '\u3400'<=match[0]<='\u9fff':
            terms.append(match)
            continue
        terms.extend(ch for ch in match if ch not in STOP)
        terms.extend(match[i:i+2] for i in range(len(match)-1)
                     if match[i:i+2] not in STOP and not set(match[i:i+2])<=STOP)
    return terms


def _sections(text):
    boundary=re.compile(r'^##\s+(.+)$',re.M)
    headings=list(boundary.finditer(text))
    return tuple((m[1].strip(),text[m.end():headings[i+1].start() if i+1<len(headings) else len(text)].strip())
                 for i,m in enumerate(headings))


def _pieces(text):
    for para in re.split(r'\n\s*\n',text.strip()):
        while len(para)>PASSAGE_SIZE:
            end=max(para.rfind('。',PASSAGE_SIZE//2,PASSAGE_SIZE),para.rfind('；',PASSAGE_SIZE//2,PASSAGE_SIZE))
            offset=end+1 if end>=0 else PASSAGE_SIZE
            yield para[:offset].strip()
            para=para[offset:].strip()
        if para:
            yield para


class Library:
    def __init__(self):
        raw=json.loads((DIR/'index.json').read_text(encoding='utf-8-sig'))
        self.articles={}
        passages=[]
        for meta in raw['articles']:
            key=meta['id']
            if (not re.fullmatch(r'[a-z0-9-]+',key) or meta['category'] not in CATEGORIES or
                    not re.fullmatch(r'[a-z0-9-]+\.md',meta['file']) or key in self.articles or
                    meta['category']=='store' and not meta.get('store_id')):
                raise ValueError('无效的知识文档元数据: '+key)
            if meta.get('available_from'):
                date.fromisoformat(meta['available_from'])
            sections=_sections((DIR/meta['file']).read_text(encoding='utf-8-sig'))
            if len(sections)<2 or any(not text for _,text in sections):
                raise ValueError('知识文档需要完整章节正文: '+key)
            item={**meta,'version':meta.get('version',raw['version']),
                  'section_count':len(sections),'characters':sum(len(body) for _,body in sections)}
            self.articles[key]=(item,sections)
            for section_n,(heading,body) in enumerate(sections,1):
                for chunk_n,text in enumerate(_pieces(body),1):
                    passages.append(Passage(f'{key}-s{section_n}-{chunk_n}',key,heading,text))
        self.passages=tuple(passages)
        self.embedding_texts=tuple(self.articles[p.article_id][0]['title']+'\n'+p.heading+'\n'+p.text for p in passages)
        self.bags=tuple(Counter(_terms(value)) for value in self.embedding_texts)

    def allowed(self,meta,category,store_id,as_of):
        return ((category==ANY or category==meta['category']) and
                (not meta.get('store_id') or meta['store_id']==store_id) and
                (not as_of or not meta.get('available_from') or meta['available_from']<=as_of))

    def keyword(self, query, indices, limit):
        terms=Counter(_terms(query))
        if not terms or not indices:
            return []
        df=Counter()
        lengths={}
        for i in indices:
            bag=self.bags[i]
            lengths[i]=sum(bag.values())
            df.update(term for term in terms if term in bag)
        n=len(indices)
        average=sum(lengths.values())/n or 1
        idf={term:log(1+(n-count+.5)/(count+.5)) for term,count in df.items()}
        matches=[]
        for i in indices:
            bag=self.bags[i]
            norm=1.2*(.25+.75*lengths[i]/average)
            score=sum(weight*idf[term]*(2.2*bag[term])/(bag[term]+norm)
                      for term,weight in terms.items() if term in bag)
            if score>0:
                matches.append((i,score))
        return sorted(matches,key=lambda hit:(-hit[1],hit[0]))[:limit]

    def source(self,index):
        p=self.passages[index]
        meta=self.articles[p.article_id][0]
        return {'id':p.id,'article_id':p.article_id,'heading':p.heading,'title':meta['title'],
                'category':meta['category'],'source':meta['source'],'url':meta.get('url'),
                'version':meta['version']}


@lru_cache(maxsize=1)
def _library():
    return Library()


def validate():
    _library()


def articles(category=ANY, *, store_id=None, as_of=None):
    if category not in (*CATEGORIES,ANY):
        raise ValueError('未知知识分类')
    library=_library()
    return [meta for meta,_ in library.articles.values() if library.allowed(meta,category,store_id,as_of)]


def article(article_id, *, store_id=None, as_of=None):
    library=_library()
    value=library.articles.get(article_id)
    if not value or not library.allowed(value[0],ANY,store_id,as_of):
        raise ValueError('该文档在当前工作区不可用')
    meta,sections=value
    return {**meta,'sections':[{'heading':heading,'text':body} for heading,body in sections]}


def _retrieval_query(question):
    prefixes=('结合之前的经验','结合历史经验','结合门店知识','根据门店知识','帮我看看','请帮我','请问')
    focused=question.strip()
    for prefix in prefixes:
        if focused.startswith(prefix):
            focused=focused.removeprefix(prefix).lstrip('，。  ')
    for verb in ('分析一下','解释一下','分析','解释'):
        if focused.startswith(verb):
            focused=focused.removeprefix(verb).lstrip('，。  ')
            break
    return focused or question


def search(question, *, category=ANY, store_id=None, as_of=None, limit=4):
    if category not in (*CATEGORIES,ANY) or type(limit) is not int or not 1<=limit<=8:
        raise ValueError('检索分类或条数无效')
    if not isinstance(question,str) or not 1<=len(question.strip())<=1800:
        raise ValueError('请输入1到1800字的检索问题')

    query=question.strip()
    focused=_retrieval_query(query)
    library=_library()
    indices=tuple(i for i,p in enumerate(library.passages)
                  if library.allowed(library.articles[p.article_id][0],category,store_id,as_of))
    lane_limit=max(10,limit*3)
    vector_status='ready'
    with ThreadPoolExecutor(max_workers=1) as executor:
        vector_job=executor.submit(rank_similar,focused,library.embedding_texts,indices,limit=lane_limit)
        keywords=library.keyword(focused,indices,lane_limit)
        try:
            vectors=vector_job.result()
        except EmbeddingsUnavailable:
            vectors=[]
            vector_status='unavailable'

    ranks={name:{i:(rank,score) for rank,(i,score) in enumerate(items,1)}
           for name,items in (('keyword',keywords),('vector',vectors))}
    candidates=sorted(set(ranks['keyword'])|set(ranks['vector']))
    def fusion(i):
        return sum(1/(FUSION_K+lane[i][0]) for lane in ranks.values() if i in lane)

    hits=[]
    per_article=defaultdict(int)
    for i in sorted(candidates,key=lambda i:(-fusion(i),i)):
        source=library.source(i)
        doc=source['article_id']
        if per_article[doc]>=2:
            continue
        per_article[doc]+=1
        rank={f'{name}_rank':lane[i][0] if i in lane else None for name,lane in ranks.items()}
        hits.append({**source,**rank,'text':library.passages[i].text,'rrf_score':round(fusion(i),6)})
        if len(hits)>=limit:
            break

    def lane_rows(items):
        return [{**library.source(i),'rank':rank,'score':round(score,4)}
                for rank,(i,score) in enumerate(items,1)]

    return {'status':'ok' if hits else 'no_data','mode':'hybrid' if vector_status=='ready' else 'keyword_fallback',
            'vector_model':MODEL_ID if vector_status=='ready' else None,'vector_status':vector_status,
            'category':category,'query':query,'retrieval_query':focused,'hits':hits,'recall':{
                'keyword':lane_rows(keywords),'vector':lane_rows(vectors)}}
