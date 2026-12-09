'use strict';

const shortcutLists = {};
let moreBoardShortcuts=false;
const workspaceNames = {board:'实时经营看板',wind:'每日经营风向'};
let shortcutDialogView;

async function refreshShortcuts(view=workspacePage) {
  const config=await api('/api/assistant/shortcuts?view='+encodeURIComponent(view));
  if(!shortcutLists[view]||config.revision>shortcutLists[view].revision){
    shortcutLists[view]=config;
    if(view===workspacePage)renderShortcuts();
  }
}

function renderShortcuts() {
  const area=$('#assistant-shortcuts');
  const config=shortcutLists[workspacePage];
  const wind=workspacePage==='wind';
  $('#wind-shortcuts').hidden=!wind||!config;
  area.hidden=wind||!config;
  if(!config)return;
  if(wind){
    renderWindShortcuts(config);
    return;
  }
  const expanded=moreBoardShortcuts;
  const shown=config.items.filter(item=>item.visible);
  const featured=expanded?shown:shown.slice(0,4);
  area.innerHTML=`<div class="shortcut-heading"><span>常用功能</span>
    <button data-action="shortcut-manager" class="shortcut-link">管理</button></div>
    <div class="shortcut-pills" id="shortcut-pills">${featured.map(item=>`<button class="shortcut-pill"
      title="${esc(item.title)}" data-shortcut-run="${esc(item.id)}">${esc(item.title)}</button>`).join('')}
      ${shown.length>4?`<button class="shortcut-link" data-action="shortcut-more" aria-controls="shortcut-pills"
        aria-expanded="${expanded}">${expanded?'收起':'更多 '+(shown.length-4)}</button>`:''}
      ${!shown.length?`<button class="shortcut-link" data-action="shortcut-add">＋ 添加功能</button>`:''}
    </div>`;
}

function toggleShortcutList() {
  moreBoardShortcuts=!moreBoardShortcuts;
  renderShortcuts();
  $('[data-action="shortcut-more"]')?.focus();
}

async function runShortcut(id) {
  const item=shortcutLists[workspacePage]?.items.find(entry=>entry.id===id&&entry.visible);
  if(!item)return;
  if(item.route.startsWith('open:')){
    return actions[item.route.slice(5)]();
  }
  return sendChat({text:item.prompt,shortcut_id:id,shortcut_view:workspacePage},{preserveComposer:true});
}

async function openShortcutManager() {
  shortcutDialogView=workspacePage;
  await refreshShortcuts(shortcutDialogView);
  if(shortcutDialogView!==workspacePage)return;
  renderShortcutManager();
  restoreShortcutFocus('shortcut-manager');
}

function restoreShortcutFocus(action) {
  $('#modal').addEventListener('close',()=>{
    const host=$(workspacePage==='wind'?'#wind-shortcuts':'#assistant-shortcuts');
    const target=host.querySelector('[data-action="'+action+'"]');
    (target&&!target.closest('[hidden]')?target:
      host.querySelector('[data-action="wind-shortcut-toggle"]'))?.focus({preventScroll:true});
  },{once:true});
}

const windSmallScreen=matchMedia('(max-width: 900px)');
const windOpenChoice={};
const windShortcutDetails={
  new_product:'选配方、做小样、安排试卖',
  competitor:'看周边门店和头部品牌动作',
  promotion:'定目标、预算和对照方案',
  supplier:'比较到店成本、品质和交期',
};

function windOpenKey() {
  return windSmallScreen.matches?'mobile':'desktop';
}

function windShortcutsOpen() {
  const key=windOpenKey();
  if(Object.hasOwn(windOpenChoice,key))return windOpenChoice[key];
  try{
    const saved=localStorage.getItem('wind-shortcuts-'+key);
    if(saved==='open'||saved==='closed')return saved==='open';
  }catch{}
  return key==='desktop';
}

function renderWindShortcuts(config) {
  const open=windShortcutsOpen();
  const shown=config.items.filter(item=>item.visible);
  const host=$('#wind-shortcuts');
  const messages=$('#messages');
  const nearBottom=messages.scrollHeight-messages.scrollTop-messages.clientHeight<28;
  host.classList.toggle('is-open',open);
  host.innerHTML=`<div class="wind-shortcut-head">
      <h3 id="wind-shortcut-title">和助手一起做</h3>
      <button class="wind-shortcut-manage" data-action="shortcut-manager">管理</button>
      <button class="wind-shortcut-toggle" data-action="wind-shortcut-toggle"
        aria-expanded="${open}" aria-controls="wind-shortcut-content">${open?'收起':'展开'}
        <i class="wind-shortcut-chevron" aria-hidden="true"></i></button>
    </div>
    <div id="wind-shortcut-content" class="wind-shortcut-content" ${open?'':'hidden'}>
      ${shown.length?`<div class="wind-shortcut-grid">${shown.map(item=>`<button class="wind-shortcut-item"
        data-shortcut-run="${esc(item.id)}" title="${esc(item.title)}">
        <strong>${esc(item.title)}</strong>
        <span>${esc(windShortcutDetails[item.id]||item.prompt)}</span>
        <i aria-hidden="true">↗</i></button>`).join('')}</div>`:
        '<p class="muted wind-shortcut-empty">还没有显示的功能。可新建功能，或在管理中显示已有功能。</p>'}
      <div class="wind-shortcut-footer"><button data-action="shortcut-add">＋ 新建功能</button></div>
    </div>`;
  if(nearBottom)messages.scrollTop=messages.scrollHeight;
}

function toggleWindShortcuts() {
  const open=!windShortcutsOpen();
  const key=windOpenKey();
  windOpenChoice[key]=open;
  try{localStorage.setItem('wind-shortcuts-'+key,open?'open':'closed')}catch{}
  renderWindShortcuts(shortcutLists.wind);
  $('#wind-shortcuts [data-action="wind-shortcut-toggle"]').focus({preventScroll:true});
}

windSmallScreen.addEventListener('change',()=>{
  if(workspacePage==='wind'&&shortcutLists.wind)renderWindShortcuts(shortcutLists.wind);
});

document.getElementById('wind-shortcuts').addEventListener('keydown',event=>{
  if(event.key==='Escape'&&windShortcutsOpen()){
    event.preventDefault();
    toggleWindShortcuts();
  }
});

function shortcutAlert() {
  return '<p id="shortcut-error" class="shortcut-error" role="alert" hidden></p>';
}

function shortcutDialogError(error) {
  const notice=$('#shortcut-error');
  if(!notice||!$('#modal').open)throw error;
  notice.textContent=error.message;
  notice.hidden=false;
}

function renderShortcutManager(focusId) {
  const {items,routes}=shortcutLists[shortcutDialogView];
  modal(workspaceNames[shortcutDialogView]+' · 常用功能',`<div class="shortcut-manager-head">
    <p class="muted">调整顺序，或隐藏暂时用不到的功能。</p>
    <button data-action="shortcut-add" class="primary">＋ 新建功能</button>
  </div>
  ${shortcutAlert()}
  <ul class="shortcut-manage-list">${items.map((item,index)=>`<li data-shortcut-row="${esc(item.id)}">
      <div class="shortcut-record"><b>${esc(item.title)}</b>
        <small>${item.builtin?'内置':esc(routes[item.route])}${item.visible?'':' · 已隐藏'}</small></div>
      <div class="shortcut-row-actions">
        <button class="quiet" data-shortcut-id="${esc(item.id)}" data-shortcut-command="up"
          aria-label="上移 ${esc(item.title)}" title="上移" ${index===0?'disabled':''}>↑</button>
        <button class="quiet" data-shortcut-id="${esc(item.id)}" data-shortcut-command="down"
          aria-label="下移 ${esc(item.title)}" title="下移" ${index===items.length-1?'disabled':''}>↓</button>
        <button class="outline" data-shortcut-id="${esc(item.id)}" data-shortcut-command="visibility"
          aria-label="${item.visible?'隐藏':'显示'} ${esc(item.title)}">${item.visible?'隐藏':'显示'}</button>
        ${item.builtin?'':`<button class="outline" data-shortcut-id="${esc(item.id)}" data-shortcut-command="edit"
          aria-label="编辑 ${esc(item.title)}">编辑</button>`}
      </div>
    </li>`).join('')}</ul>`);
  [...document.querySelectorAll('[data-shortcut-row]')].find(row=>row.dataset.shortcutRow===focusId)
    ?.querySelector('[data-shortcut-command="visibility"]')?.focus({preventScroll:true});
}

function openShortcutEditor(item) {
  const config=shortcutLists[shortcutDialogView];
  modal(item?'编辑功能':'新建常用功能',`<form id="shortcut-form" class="shortcut-form" data-shortcut-id="${esc(item?.id||'')}">
    <label for="shortcut-title">功能名称</label>
    <input id="shortcut-title" name="title" value="${esc(item?.title||'')}" placeholder="例如：低糖热饮试卖" maxlength="20" required>
    <label for="shortcut-route">执行方式</label>
    <select id="shortcut-route" name="route">${options(config.routes,item?.route||
      (shortcutDialogView==='wind'?'skill:new_product':'ask'))}</select>
    <label for="shortcut-prompt">每次点击时发给助手的指令</label>
    <textarea id="shortcut-prompt" name="prompt" rows="4" maxlength="1000"
      placeholder="${shortcutDialogView==='wind'?'例如：用现有乌龙茶底做一款低糖热饮，给我试卖方案。':'例如：比较今天与上个同星期的到店净销售额，看看哪些品类贡献最大。'}"
      required>${esc(item?.prompt||'')}</textarea>
    ${shortcutAlert()}
    <div class="shortcut-editor-actions">
      ${item?`<button type="button" class="shortcut-delete" data-shortcut-id="${esc(item.id)}"
        data-shortcut-command="remove">删除功能</button>`:''}
      <button type="button" class="outline" data-action="shortcut-back">返回</button>
      <button type="submit" class="primary">保存功能</button>
    </div></form>`);
  $('#shortcut-title').focus();
}

async function addShortcut() {
  const direct=!$('#modal').open;
  if(!$('#shortcut-error')||direct){
    shortcutDialogView=workspacePage;
    await refreshShortcuts(shortcutDialogView);
  }
  openShortcutEditor();
  if(direct)restoreShortcutFocus('shortcut-add');
}

async function changeShortcut(data) {
  const view=shortcutDialogView;
  const revision=shortcutLists[view].revision;
  const config=await api('/api/assistant/shortcuts',{view,revision,...data});
  shortcutLists[view]=config;
  if(view===workspacePage)renderShortcuts();
  if($('#modal').open&&shortcutDialogView===view)renderShortcutManager(data.id);
}

async function manageShortcut(button) {
  const id=button.dataset.shortcutId;
  const command=button.dataset.shortcutCommand;
  const item=shortcutLists[shortcutDialogView].items.find(entry=>entry.id===id);
  if(!item)return;
  if(command==='edit'){
    openShortcutEditor(item);
    return;
  }
  if(command==='remove'&&!window.confirm('删除自定义功能「'+item.title+'」？'))return;
  const change=command==='visibility'?{action:'visibility',visible:!item.visible}:
    command==='remove'?{action:'remove'}:{action:'move',direction:command};
  try{await changeShortcut({id,...change})}catch(error){shortcutDialogError(error)}
}

async function saveShortcut(form) {
  const data=Object.fromEntries(new FormData(form));
  try{
    await changeShortcut({action:'save',...data,...(form.dataset.shortcutId?{id:form.dataset.shortcutId}:{})});
  }catch(error){shortcutDialogError(error)}
}
