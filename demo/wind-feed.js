'use strict';

let workspacePage = new URLSearchParams(location.search).get('view')==='wind'?'wind':'board';
const windMode=new URLSearchParams(location.search).get('source')==='replay'?'simulated':'public';
let windSearchDraft='', windSearchResult, windSearching=false, windSearchRequest=0;
let windData, windDays=windMode==='public'?30:7, windFetch=0;
const workspaceScroll = {board:0, wind:0};
const windPhases = {upcoming:'即将发生', active:'当前相关', past:'已发布', reference:'参考档案'};
const windLegacySections = [
  ['nearby','周边动态',['local']],
  ['brands','品牌与竞品',['competitor']],
  ['customers','消费与客群',['consumption','audience']],
  ['trending','热点与内容',['hotspot']],
  ['supply','供应链与商业',['supply']],
  ['followed','关注来源',['followed']],
];

function syncWorkspace() {
  document.body.classList.toggle('public-wind-mode',workspacePage==='wind'&&windMode==='public');
  $('#dashboard').hidden=workspacePage!=='board';
  $('#wind-panel').hidden=workspacePage!=='wind';
  if($('#assistant-shortcuts').dataset.view!==workspacePage){
    $('#assistant-shortcuts').dataset.view=workspacePage;
    renderShortcuts();
  }
  document.querySelectorAll('[data-workspace]').forEach(button=>{
    if(button.dataset.workspace===workspacePage)button.setAttribute('aria-current','page');
    else button.removeAttribute('aria-current');
  });
  if(state){
    const publicView=workspacePage==='wind'&&windMode==='public';
    const name=state.store_name;
    $('.topbar .controls').hidden=publicView;
    $('#store-name').textContent=name;
    $('#store-caption').textContent='门店管家持续服务中';
    document.title=name+' · '+(workspacePage==='wind'?'每日经营风向':'经营看板');
  }
}

async function openWorkspace(page, writeHistory=true) {
  if(page===workspacePage)return;
  if(busy)throw Error('助手正在处理上一条消息，请稍候切换');
  workspaceScroll[workspacePage]=scrollY;
  workspacePage=page;
  if(writeHistory){
    const url=new URL(location.href);
    if(page==='wind')url.searchParams.set('view','wind');
    else url.searchParams.delete('view');
    url.hash='';
    if (location.protocol !== 'file:') history.pushState(null,'',url);
  }
  syncWorkspace();
  await Promise.all([refreshWorkspace(),initChat(),refreshShortcuts().catch(error=>toast(error.message))]);
  scrollTo(0,workspaceScroll[page]);
}

function refreshWorkspace() {
  return workspacePage==='wind'?refreshWind():refreshBoard();
}

async function refreshWind() {
  const token=++windFetch;
  if(!windData || windData.mode!==windMode ||
     (windMode==='simulated' && (windData.scenario!==state.scenario || windData.as_of!==state.minute))){
    $('#wind-panel').innerHTML='<p class="loading">正在读取经营风向…</p>';
  }
  try{
    const next=await api('/api/external/feed?mode='+windMode+'&days='+windDays);
    if(token!==windFetch || next.mode!==windMode ||
       (next.mode==='simulated' && (next.scenario!==state.scenario || next.as_of!==state.minute)))return;
    const changed=JSON.stringify(windData)!==JSON.stringify(next);
    windData=next;
    if(workspacePage==='wind'&&(changed||!$('#wind-search-form'))){syncWorkspace();renderWind()}
  }catch(error){
    if(token===windFetch)$('#wind-panel').innerHTML='<div class="error">'+esc(error.message)+
        ' <button class="quiet" data-action="wind-refresh">重新读取</button></div>';
  }
}

function shortDate(value) {
  return value.slice(5).replace('-','月')+'日';
}

function windWindow(item) {
  if(item.origin==='public'){
    if(item.kind==='news'&&!item.published_at)return '发布时间未标注';
    const time=Number.isInteger(item.start)?' · '+clock(item.start)+'–'+clock(item.end):'';
    return shortDate(item.day)+time+(item.reference?' · 档案':'');
  }
  const endDate=item.until_day!==item.day?' 至 '+shortDate(item.until_day):'';
  const dayLabel=item.day===windData?.day?'今天':shortDate(item.day);
  return dayLabel+endDate+' · '+clock(item.start)+'–'+clock(item.end);
}

function windMeta(item) {
  const placement={pinned:'手动加入',followed:'关注来源',reference:'案例资料'}[item.wind_placement];
  return `<p class="wind-meta">${esc(windWindow(item))} · ${esc(item.status_label)}${placement?' · '+placement:''}</p>`;
}

function windButtons(item) {
  const saved=windData.favorites.some(entry=>entry.id===item.id);
  return `<div class="wind-actions">
    <button class="quiet wind-bookmark" data-wind-save="${esc(item.id)}" aria-pressed="${saved}">
      <span aria-hidden="true">${saved?'★':'☆'}</span> ${saved?'已收藏':'收藏'}</button>
    ${windData.pinned_ids?.includes(item.id)?`<button class="quiet" data-wind-unpin="${esc(item.id)}">移出今日</button>`:''}
    <button class="quiet" data-wind-open="${esc(item.id)}">查看依据</button>
    <button class="outline" data-wind-ask="${esc(item.id)}">问助手怎么做 ↗</button></div>`;
}

function windMedia(item) {
  const data=item.media;
  if(!data)return '';
  const caption=data.caption?'<figcaption>'+esc(data.caption)+'</figcaption>':'';
  if(data.type==='image'){
    return `<figure class="wind-media wind-photo"><img src="${esc(data.src.startsWith('/media/') ? data.src.slice(1) : data.src)}" alt="${esc(data.alt)}" loading="lazy" decoding="async">${caption}</figure>`;
  }
  if(data.type==='video'){
    return `<figure class="wind-media wind-video">
      <button data-wind-player="${esc(item.id)}" aria-label="播放${esc(data.caption)}">
        <span class="wind-video-play" aria-hidden="true">▶</span>
        <span><b>观看校园视频</b><small>${esc(data.caption)}</small></span>
      </button></figure>`;
  }
  if(data.type==='words'){
    return `<figure class="wind-media wind-words"><span class="wind-media-label">${esc(data.eyebrow)}</span>
      <div>${data.words.map(word=>'<strong>'+esc(word)+'</strong>').join('')}</div>${caption}</figure>`;
  }
  if(data.type==='metrics'){
    return `<figure class="wind-media wind-metrics"><span class="wind-media-label">${esc(data.eyebrow)}</span>
      <div>${data.metrics.map(metric=>`<span><small>${esc(metric.label)}</small>
        <b>${esc(metric.value)}<em>${esc(metric.unit)}</em></b></span>`).join('')}</div>${caption}</figure>`;
  }
  if(data.type==='bars'){
    const maximum=Math.max(1,...data.bars.map(bar=>bar.value));
    return `<figure class="wind-media wind-bars"><span class="wind-media-label">${esc(data.eyebrow)}</span>
      <div>${data.bars.map(bar=>`<div><span>${esc(bar.label)}</span><i style="--value:${bar.value/maximum*100}%"
        aria-hidden="true"></i><b>${bar.value}%</b></div>`).join('')}</div>${caption}</figure>`;
  }
  return '';
}

function windCard(item, featured=false) {
  const media=windMedia(item);
  return `<article class="wind-card ${featured?'wind-featured':''} ${media?'with-media':''}" data-wind-id="${esc(item.id)}">
    ${media}
    <div class="wind-copy">
    ${windMeta(item)}
    <h4>${esc(item.title)}</h4>
    <p class="wind-fact">${esc(item.fact===item.title?item.sample_scope:item.fact)}</p>
    ${item.kind!=='followed'?`<div class="wind-advice"><b>可以先做</b><p>${esc(item.advice)}</p></div>`:''}
    <div class="wind-card-foot"><span>${esc(item.source)} · ${esc(item.region)}
      ${item.origin==='public'?sourceLink(item.source_url,'原文 ↗'):''}</span>${windButtons(item)}</div>
    </div>
  </article>`;
}

function windSectionsHtml(sections, featuredId) {
  return sections.map(section=>`<section class="wind-section" aria-labelledby="wind-section-${esc(section.id)}">
      <h3 class="wind-section-strip" id="wind-section-${esc(section.id)}">${esc(section.title)}</h3>
      ${section.items.map(item=>windCard(item,item.id===featuredId)).join('')||
        '<p class="wind-empty">暂无匹配内容。可以搜索后加入这个板块。</p>'}
      ${section.references?.length?`<details class="wind-section-references">
        <summary>查看之前收录的 ${section.references.length} 条</summary>
        ${section.references.map(item=>windCard(item,item.id===featuredId)).join('')}
      </details>`:''}
    </section>`).join('');
}

function editionLabel(data) {
  if(data.mode==='simulated')return '回放至 '+esc(data.day)+' '+clock(data.as_of);
  const edition=data.edition;
  if(!edition||edition.status==='running'||!edition.details?.coverage_day)
    return '案例精选 · 每天 06:00 更新检索资料';
  if(edition.status==='unavailable')return '案例精选 · 外部资料暂未更新';
  return '案例精选 · 已更新 '+esc(shortDate(edition.details.coverage_day))+' 的检索资料';
}

function windSearchItems(result, {ask=true}={}) {
  const blocks=windData?.config_sections?.filter(section=>section.enabled)||[];
  const selected=windData?.pinned_ids||[];
  const choices=Object.fromEntries(blocks.map(section=>[section.id,section.title]));
  return result.items.map(item=>`<article class="wind-search-result" data-wind-result="${esc(item.id)}">
    <div><button class="wind-result-title" data-wind-open="${esc(item.id)}">${esc(item.title)}</button>
      <p class="source-note">${esc(item.source)} · ${esc(windWindow(item))} ${sourceLink(item.source_url,'来源 ↗')}</p></div>
    <div class="wind-search-actions">${blocks.length?`<select class="wind-target-section" aria-label="选择要加入的板块">
      ${options(choices,blocks.find(section=>section.id!=='followed')?.id||blocks[0].id)}</select>
      <button class="outline" data-wind-pin="${esc(item.id)}" ${selected.includes(item.id)?'disabled':''}>
      ${selected.includes(item.id)?'今日已加入':'加入今日'}</button>`:''}
      ${ask?`<button class="quiet" data-wind-ask="${esc(item.id)}">问助手</button>`:''}</div>
  </article>`).join('');
}

function windSearchHtml() {
  if(windSearching)return '<p class="wind-search-status" role="status">正在查找相关资料…</p>';
  const result=windSearchResult;
  if(!result)return '';
  const note=result.provider==='bailian_web_search'?'来自百炼联网搜索及已收录资料。':
    result.status==='unavailable'?'联网搜索暂不可用，以下是已有资料。':
    result.status==='sources_only'?'联网搜索暂未返回结果，以下是公开订阅与已收录资料。':
    result.status==='local_only'?'演示回放仅搜索当前情境的资料。':'';
  const more=result.status!=='local_only'&&result.status!=='ok'?
    sourceLink('https://www.baidu.com/s?wd='+encodeURIComponent(result.query),'在网页上继续查 ↗'):'';
  return `<div class="wind-search-heading"><b>「${esc(result.query)}」的搜索结果</b>
    <button class="quiet" data-action="wind-clear-search">关闭结果</button></div>
    ${note?`<p class="wind-search-status">${note} ${more}</p>`:''}
    ${windSearchItems(result)||'<p class="wind-search-status">未找到匹配资料。可以试试品牌、商品或地点名称。</p>'}`;
}

async function searchWind(query) {
  windSearchDraft=query.trim();
  const request=++windSearchRequest, mode=windMode;
  windSearching=true;
  updateWindSearch();
  try {
    const result=await api('/api/wind/search',{mode,query:windSearchDraft});
    if(request===windSearchRequest&&mode===windMode)windSearchResult=result;
  }finally{
    if(request===windSearchRequest){
      windSearching=false;
      updateWindSearch();
    }
  }
}

function updateWindSearch() {
  const target=$('#wind-search-results');
  if(target){
    target.hidden=!windSearching&&!windSearchResult;
    target.innerHTML=windSearchHtml();
  }
}

function clearWindSearch() {
  ++windSearchRequest;
  windSearchResult=null;
  windSearching=false;
  updateWindSearch();
}

async function askWindSearch() {
  const value=($('#wind-search-query')?.value||windSearchDraft).trim();
  if(value.length<2)throw Error('请输入至少2个字的关键词');
  return sendChat({command:'wind_search',query:value,text:'帮我查「'+value+'」的经营风向'});
}

async function editWindPin(button) {
  const within=button.closest('[data-wind-result]');
  const id=button.dataset.windPin||button.dataset.windUnpin;
  const add=!!button.dataset.windPin;
  await api('/api/wind/pins',{mode:windMode,id,pinned:add,section_id:within?.querySelector('select')?.value});
  await refreshWind();
  if(conversation?.messages.some(message=>message.payload?.result?.query_spec?.metric==='wind_search'))renderChat();
  toast(add?'已加入今日风向':'已从今日风向移除');
}

function renderWind() {
  const data=windData;
  if(!data)return;
  const sections=data.sections??windLegacySections.map(([id,title,kinds])=>({
    id,title,items:data.items.filter(item=>kinds.includes(item.kind)),
  })).filter(section=>section.items.length);
  const openReferences=Array.from(document.querySelectorAll('.wind-section-references[open]'),
    row=>row.closest('section').getAttribute('aria-labelledby'));
  $('#wind-panel').innerHTML=`<div class="wind-heading">
    <div><h2>每日经营风向</h2><p class="sub">${editionLabel(data)}</p>${data.shop
      ?'<p class="sub wind-prototype">以清华大学观畴园蜜雪冰城为原型</p>'
      :''}</div>
    <div class="wind-controls">
      <label class="sr-only" for="wind-days">信息时间范围</label>
      <select id="wind-days">${options(Object.fromEntries([3,7,14,30,60,90].map(days=>[days,'最近 '+days+' 天'])),String(windDays))}</select>
      <button class="outline" data-action="wind-sections">板块配置</button>
      <button class="outline" data-action="wind-sources">关注来源</button>
      <button class="outline" data-action="wind-favorites">收藏夹${data.favorites.length?' · '+data.favorites.length:''}</button>
    </div>
  </div>
  <form id="wind-search-form" class="wind-search-bar" role="search" aria-label="搜索每日经营风向">
    <label class="sr-only" for="wind-search-query">搜索关键词</label>
    <input type="search" id="wind-search-query" name="query" value="${esc(windSearchDraft)}"
      placeholder="搜索品牌、新品、周边活动或供应商" minlength="2" maxlength="100" required>
    <button class="primary" type="submit" value="assistant">让助手查</button>
    <button class="outline" type="submit" value="search">搜索</button>
  </form>
  <div class="wind-search-results" id="wind-search-results" aria-live="polite" hidden></div>
  <div class="wind-stream">
    ${sections.length?windSectionsHtml(sections,data.featured_id):
      '<p class="wind-empty">暂无可显示的动态。可搜索添加，或调整板块需求。</p>'}
  </div>`;
  openReferences.forEach(id=>{
    const references=document.getElementById(id)?.parentElement.querySelector('.wind-section-references');
    if(references)references.open=true;
  });
  updateWindSearch();
}

function itemById(id) {
  return windData?.items.find(item=>item.id===id) || windData?.favorites.find(item=>item.id===id) ||
    windData?.sections?.flatMap(section=>section.references||[]).find(item=>item.id===id) ||
    windSearchResult?.items.find(item=>item.id===id) || conversation?.messages.flatMap(message=>
      message.payload?.result?.query_spec?.metric==='wind_search'?message.payload.result.data.items:[])
      .find(item=>item.id===id);
}

function showWindFavorites() {
  const entries=windData?.favorites||[];
  modal('收藏夹',`<div class="wind-dialog-list">${entries.map(item=>`<article class="wind-list-row">
      <div><button class="wind-favorite-title" data-wind-open="${esc(item.id)}">${esc(item.title)}</button>
      <p>${esc(item.source)} · ${esc(windWindow(item))} ${sourceLink(item.source_url,'原文 ↗')}</p></div>
      <button class="outline" data-wind-save="${esc(item.id)}" data-wind-dialog="favorites">取消收藏</button>
    </article>`).join('')||'<p class="muted">还没有收藏。可以把想回看的动态收藏在这里。</p>'}</div>`);
}

async function toggleWindFavorite(button) {
  const mode=windMode, id=button.dataset.windSave, item=itemById(id);
  if(!item)return;
  const saved=!windData.favorites.some(entry=>entry.id===id);
  await api('/api/wind/favorites',{id,mode,saved});
  if(windData?.mode!==mode)return;
  windData.favorites=saved?[item,...windData.favorites]:windData.favorites.filter(entry=>entry.id!==id);
  renderWind();
  if(button.dataset.windDialog==='favorites'&&$('#modal').open)showWindFavorites();
  else Array.from(document.querySelectorAll('[data-wind-save]')).find(node=>node.dataset.windSave===id)?.focus({preventScroll:true});
  toast(saved?'已收藏':'已取消收藏');
}

const windSourceStatus={queued:'待读取',loading:'读取中',ok:'已更新',error:'暂未读到'};
let windSourceTimer;
async function showWindSources() {
  modal('关注来源',`<form id="wind-source-form" class="wind-source-form">
      <label for="wind-source-url">公开网页或 RSS</label>
      <input id="wind-source-url" name="url" type="url" placeholder="https://" maxlength="900" required>
      <label for="wind-source-name">名称（选填）</label>
      <input id="wind-source-name" name="name" placeholder="例如：校园公告" maxlength="70">
      <div class="wind-source-actions"><button class="primary" type="submit">添加关注</button>
        <button type="button" class="outline" data-action="wind-source-chat">让助手添加</button></div>
      <p class="source-note">${windMode==='simulated'?'关注的条目出现在「公开资料」。':'支持公开网页及 RSS / Atom，每天 06:00 检查一次，也可手动检查。'}</p>
    </form><div id="wind-source-list" class="wind-dialog-list" aria-live="polite"></div>`);
  await updateWindSources();
}

async function updateWindSources() {
  clearTimeout(windSourceTimer);
  const list=$('#wind-source-list');
  if(!list||!$('#modal').open)return;
  const rows=await api('/api/wind/sources');
  if(!list.isConnected||!$('#modal').open)return;
  list.innerHTML=rows.map(row=>`<article class="wind-list-row">
      <div><b>${esc(row.name)}</b><p>${sourceLink(row.url,row.url)}</p>
        <p><span class="wind-source-state ${esc(row.status)}">${esc(windSourceStatus[row.status])}</span>
        ${row.checked_at?' · '+esc(row.checked_at.slice(0,16).replace('T',' ')):''}
        ${row.last_error?' · '+esc(row.last_error):''}</p></div>
      <div class="wind-source-actions"><button class="outline" data-wind-source-id="${esc(row.id)}" data-wind-source-action="refresh"
        ${['queued','loading'].includes(row.status)?'disabled':''}>立即检查</button>
        <button class="quiet" data-wind-source-id="${esc(row.id)}" data-wind-source-action="remove">取消关注</button></div>
    </article>`).join('')||'<p class="muted">还没有额外关注的信息源。</p>';
  if(rows.some(row=>['queued','loading'].includes(row.status))){
    windSourceTimer=setTimeout(()=>updateWindSources().catch(error=>toast(error.message)),1800);
  }else if(windMode==='public'&&workspacePage==='wind'){
    await refreshWind();
  }
}

async function changeWindSource(data) {
  await api('/api/wind/sources',data);
  await updateWindSources();
  toast({add:'已关注，等待首次读取',remove:'已取消关注',refresh:'已安排检查'}[data.action]);
}

function focusWindSourceChat() {
  if(busy)throw Error('助手正在处理上一条消息');
  $('#modal').close();
  showAssistant();
  $('#chat-input').value='帮我关注 ';
  sizeComposer();
  $('#chat-input').focus();
}

function windTaskHtml(message) {
  const {data,query_spec:spec}=message.payload.result;
  if(spec.metric==='wind_search'){
    return `<span class="message-type">每日经营风向</span><p>${esc(message.text)}</p>
      <div class="wind-chat-results">${windSearchItems(data,{ask:false})}</div>${messageActions(message)}`;
  }
  if(spec.metric==='wind_sources'){
    return `<span class="message-type">关注来源</span><p>${esc(message.text)}</p>
      ${messageActions(message,'<button data-action="wind-sources">管理关注来源</button>')}`;
  }
  return `<span class="message-type">${esc(data.title)}</span><p>${esc(message.text)}</p>
    ${data.planning?.summary?`<p class="source-note">${esc(data.planning.summary)}</p>`:''}
    ${data.planning?.quotes?.length?`<ul class="wind-advice-list">${data.planning.quotes.map(row=>
      `<li>方案 ${esc(row.option)} · ¥${esc(row.unit_cost_yuan)} / ${esc(row.unit)}</li>`).join('')}</ul>`:''}
    <ol class="wind-advice-list">${data.actions.map(action=>'<li>'+esc(action)+'</li>').join('')}</ol>
    ${data.evidence.length?`<details class="wind-skill-evidence"><summary>参考来源</summary>
      <ul>${data.evidence.map(item=>`<li>${sourceLink(item.source_url,item.title)}<small>${esc(item.limits)}</small></li>`).join('')}</ul>
    </details>`:''}
    <p class="source-note">调用技能 · ${esc(data.skill)}</p>
    <p><b>${esc(data.question)}</b></p>${messageActions(message)}`;
}

function sourceLink(url,label='打开原始来源 ↗') {
  if(!url)return '';
  try{
    const parsed=new URL(url);
    if(parsed.protocol==='https:')return `<a href="${esc(parsed.href)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`;
  }catch{}
  return '';
}

function showWindSource(item) {
  if(!item)return;
  modal(item.title,`<dl class="kv-list">
    <dt>来源</dt><dd>${esc(item.source)} · ${esc(item.status_label)}</dd>
    <dt>发布时间</dt><dd>${item.published_at?esc(item.published_at.slice(0,16).replace('T',' ')):'页面未标注'}</dd>
    ${item.origin==='public'?`<dt>核对日期</dt><dd>${esc(item.available_at)}</dd>`:''}
    <dt>适用窗口</dt><dd>${esc(windWindow(item))} · ${esc(windPhases[item.phase])}</dd>
    <dt>覆盖范围</dt><dd>${esc(item.sample_scope)}</dd>
    <dt>已知信息</dt><dd>${esc(item.fact)}</dd>
    <dt>证据边界</dt><dd>${esc(item.limits)}</dd>
    <dt>建议</dt><dd>${esc(item.advice)}</dd>
    <dt>接着看</dt><dd>${esc(item.check)}</dd>
  </dl><p class="source-note">来源编号 ${esc(item.id)} · ${sourceLink(item.source_url)||'模拟信息快照'}</p>
  ${item.media?.credit?`<p class="source-note">配图 ${sourceLink(item.media.credit_url,item.media.credit)}
    · ${sourceLink(item.media.license_url,'许可条款')} · 按版面裁切</p>`:''}`);
}

function openWindVideo(item) {
  const media=item?.media;
  if(media?.type!=='video'||!/^BV[\w]{10}$/.test(media.bvid))return;
  modal(item.title,`<iframe class="wind-player" title="${esc(media.caption)}"
    src="https://player.bilibili.com/player.html?bvid=${media.bvid}&autoplay=0"
    referrerpolicy="strict-origin-when-cross-origin" allow="fullscreen" allowfullscreen></iframe>
    <p class="source-note">${sourceLink(media.url,'在哔哩哔哩打开原视频 ↗')}</p>`);
  $('#modal').addEventListener('close',()=>$('#modal-body').querySelector('.wind-player')?.remove(),{once:true});
}

function askWind(item) {
  if(!item)return;
  return sendChat({command:'external_brief',text:'「'+item.title+'」这件事我可以怎么准备？',
      context:{external_id:item.id}});
}

function windBriefHtml(message) {
  const item=message.payload.result.data;
  return `<span class="message-type">每日经营风向</span><p>${esc(message.text)}</p>
    <p class="source-note">${esc(item.status_label)} · ${esc(item.source)}。${esc(item.limits)}</p>
    ${messageActions(message,`<button data-wind-message="${esc(message.id)}">查看依据</button>
      ${item.origin==='public'?sourceLink(item.source_url):`<button data-wind-diagnosis="${esc(message.id)}">查销售额影响</button>`}`)}`;
}

function analyzeWind(message) {
  const item=message.payload.result.data;
  const daysAgo=(Date.parse(state.day)-Date.parse(item.day))/86400000;
  const window=daysAgo>=7?'month':daysAgo>0?'week':'today';
  return sendChat({command:'diagnose',period:window,source_task_id:message.payload.task_id,
      text:'核查「'+item.title+'」和门店净销售额变化的关系',
      context:{external_id:item.id,as_of:state.minute,filters:{}}});
}
