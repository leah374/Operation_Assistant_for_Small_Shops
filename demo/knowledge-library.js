'use strict';

const knowledgeCategories={all:'全部',industry:'行业知识',operations:'经营知识',store:'门店知识'};
let knowledgeView={q:'',category:'all',request:0};

function knowledgePath(extra='') {
    return '/api/knowledge'+extra+(extra.includes('?')?'&':'?')+'scope='+chatScope();
}

function knowledgeMeta(item) {
    return [knowledgeCategories[item.category],item.source,item.version?'v'+item.version:''].filter(Boolean).join(' · ');
}

function knowledgeArticleButton(item) {
    return `<button type="button" class="outline" data-knowledge-article="${esc(item.article_id||item.id)}"
      ${item.heading?`data-knowledge-heading="${esc(item.heading)}"`:''}>阅读完整文档</button>`;
}

function knowledgeHitHtml(hit) {
    const ranks=[hit.keyword_rank?'关键词第 '+hit.keyword_rank+' 位':'',
                 hit.vector_rank?'向量第 '+hit.vector_rank+' 位':''].filter(Boolean).join(' · ');
    return `<article class="knowledge-result">
      <p class="source-note">${esc(knowledgeMeta(hit))}</p>
      <h3>${esc(hit.heading)}</h3><small>${esc(hit.title)}</small>
      <p>${esc(hit.text)}</p><div class="knowledge-row"><small>${esc(ranks)}</small>${knowledgeArticleButton(hit)}</div>
    </article>`;
}

function knowledgeArchiveHtml(cards) {
    return cards.map(card=>`<details><summary>${esc(card.question)} · 旧版排查卡</summary>
      <p>${esc(card.data)}</p><ol>${(card.steps||[]).map(step=>'<li>'+esc(step)+'</li>').join('')}</ol></details>`).join('');
}

function diagnosisKnowledgeHtml(result) {
    const hits=result.knowledge_matches||[];
    if(!hits.length)return '';
    const current=hits[0].article_id;
    const title=current?'行业、经营与门店资料':'历史排查方法';
    const mode=result.knowledge_mode==='hybrid'?'关键词和语义向量双路召回':
        result.knowledge_mode==='keyword_fallback'?'向量当前不可用，本次为关键词检索':'';
    return `<details class="knowledge-diagnosis"><summary>${title} · ${hits.length} 条</summary>
      ${mode?`<p class="source-note">${mode}。上述资料提供背景，销售额结论由当期证据支持。</p>`:''}
      ${current?hits.map(knowledgeHitHtml).join(''):knowledgeArchiveHtml(hits)}</details>`;
}

function knowledgeArticleCard(item) {
    return `<article class="knowledge-result"><p class="source-note">${esc(knowledgeMeta(item))}</p>
      <h3>${esc(item.title)}</h3><p>${esc(item.summary)}</p>
      <div class="knowledge-row"><small>${item.section_count} 章 · ${item.characters} 字</small>${knowledgeArticleButton(item)}</div></article>`;
}

function knowledgeLanes(recall) {
    return `<div class="knowledge-lanes">${Object.entries({keyword:'关键词召回 · BM25',vector:'向量召回 · BGE'}).map(([lane,label])=>`
      <details><summary>${label} · ${recall[lane]?.length||0} 个段落</summary>
      ${recall[lane]?.length?`<ol>${recall[lane].slice(0,6).map(hit=>`<li>${esc(hit.heading)}
       <small>${esc(hit.title)} · ${lane==='vector'?'相似度':'BM25'} ${esc(hit.score)}</small></li>`).join('')}</ol>`:'<p class="muted">当前无可用命中。</p>'}</details>
    `).join('')}</div>`;
}

async function loadKnowledge() {
    const list=$('#knowledge-list');
    if(!list)return;
    const {q,category}=knowledgeView;
    const request=++knowledgeView.request;
    list.innerHTML='<p class="loading">正在检索经营资料…</p>';
    const query=knowledgePath('?category='+encodeURIComponent(category)+'&q='+encodeURIComponent(q));
    try{
        const result=await api(query);
        if(request!==knowledgeView.request||list!==$('#knowledge-list'))return;
        if(q){
            const summary=result.mode==='hybrid'?'关键词 + 中文语义向量 · RRF 融合':'当前向量暂不可用，显示关键词结果';
            list.innerHTML=`<p class="knowledge-mode">${summary}</p>${knowledgeLanes(result.recall)}
                <div class="knowledge-results">${result.hits.map(knowledgeHitHtml).join('')||'<p class="muted">没有找到匹配段落。</p>'}</div>`;
            return;
        }
        list.innerHTML=`<p class="knowledge-mode">${result.articles.length} 篇资料 · 按章节索引</p>
          <div class="knowledge-results">${result.articles.map(knowledgeArticleCard).join('')}</div>`;
    }catch(error){
        if(request===knowledgeView.request&&list===$('#knowledge-list')){
            list.innerHTML=`<p class="notice">${esc(error.message)}</p>`;
        }
    }
}

async function knowledgeModal() {
    if(chatScope()==='public'&&knowledgeView.category==='store')knowledgeView.category='all';
    const cats=chatScope()==='public'?{all:'全部',industry:'行业知识',operations:'经营知识'}:knowledgeCategories;
    modal('经营知识库',`<form id="knowledge-search-form" class="knowledge-search">
      <input id="knowledge-search" name="q" value="${esc(knowledgeView.q)}" placeholder="搜索经营问题或资料" maxlength="1800" aria-label="搜索经营知识">
      <select id="knowledge-category" name="category" aria-label="知识分类">${options(cats,knowledgeView.category)}</select>
      <button class="primary" type="submit">检索</button>
    </form><div id="knowledge-list" aria-live="polite"></div>`);
    await loadKnowledge();
}

async function searchKnowledgeForm(form) {
    knowledgeView.q=form.elements.q.value.trim();
    knowledgeView.category=form.elements.category.value;
    await loadKnowledge();
}

async function openKnowledgeArticle(id, heading) {
    knowledgeView.request++;
    const item=await api(knowledgePath('/article?id='+encodeURIComponent(id)));
    const sources=item.sources?.length?item.sources:item.url?[{title:item.source,url:item.url}]:[];
    modal(item.title,`<article class="knowledge-document">
      <div class="knowledge-row"><p class="source-note">${esc(knowledgeMeta(item))}</p>
      <button type="button" class="outline" data-action="knowledge">返回知识库</button></div>
      <p>${esc(item.summary)}</p>
      ${item.sections.map((section,i)=>`<section class="knowledge-section" id="knowledge-section-${i}" tabindex="-1"
          ${section.heading===heading?'aria-current="true"':''}>
          <h3>${esc(section.heading)}</h3>
          ${section.text.split(/\n\s*\n/).map(paragraph=>'<p>'+esc(paragraph)+'</p>').join('')}
      </section>`).join('')}
      ${sources.length?`<p class="source-note">${sources.map(link=>sourceLink(link.url,link.title+' ↗')).join(' · ')}</p>`:''}
    </article>`);
    $('.knowledge-section[aria-current=true]')?.focus();
}
