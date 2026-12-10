'use strict';
const $=s=>document.querySelector(s),esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const cash=n=>'¥'+((n||0)/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2}),delta=n=>(n>=0?'+':'−')+cash(Math.abs(n)),pct=n=>n==null?'—':(n*100).toFixed(1)+'%',clock=n=>String(Math.floor(n/60)).padStart(2,'0')+':'+String(n%60).padStart(2,'0');
const labels={supported:'有证据支持',hypothesis:'待核实',refuted:'已反证',completed:'已形成建议',awaiting_input:'需要你补充',awaiting_scope:'先确认范围',data_blocked:'数据不足',pending:'待执行',done:'已完成',stopped:'已停止',review:'需要复核',tentative:'暂定经验',verified:'已验证',active:'有效',archived:'已停用',retracted:'已撤回'};
let state,dash,conversation,conversationId,period='today',dimension='product',parent='全部',adDimension='plan',pendingContext=null,busy=false,memories=[],toastTimer,messageLimit=30;
let showSalesComparison=true;
async function api(path,data){const res=await fetch(path,data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({request_id:crypto.randomUUID(),...data})}:{});const v=await res.json();if(!res.ok)throw Error(v.error||'请求未完成');return v}
function toast(t){$('#toast').textContent=t;$('#toast').classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').classList.remove('show'),4000)}
function options(items,current){return Object.entries(items).map(([k,v])=>`<option value="${esc(k)}" ${current===k?'selected':''}>${esc(v)}</option>`).join('')}
function listOptions(items,current='全部'){return items.map(v=>`<option ${v===current?'selected':''}>${esc(v)}</option>`).join('')}
function modal(title,html){$('#modal-title').textContent=title;$('#modal-body').innerHTML=html;if(!$('#modal').open)$('#modal').showModal()}
function showAssistant(){
    if(matchMedia('(max-width: 900px)').matches)document.body.classList.add('chat-open');
}
function getMessage(id){return conversation.messages.find(m=>m.id===id)}
function resultByCase(id){return [...conversation.messages].reverse().find(m=>m.kind==='diagnosis'&&m.payload.case_id===id)}
function reactTraceHtml(r){const steps=r.investigation?.loop_trace||[];if(!steps.length)return '';return '<details><summary>归因子 Agent 逐轮决策 · '+steps.length+' 轮</summary><ol>'+steps.map(s=>'<li>第 '+s.round+' 轮：'+esc(s.action_id)+' · '+esc(s.decision.selected_by)+'<br><small>'+esc(s.decision.reason||'')+' · '+esc(s.evidence_ref||'无工具引用')+'</small></li>').join('')+'</ol><p class="source-note">'+esc(r.investigation.stop_reason)+'</p></details>'}
function contextText(c){if(c?.kind==='ads')return '广告'+c.adLabel+' · '+state.periods[c.period]+' · '+clock(c.as_of);return `${state.periods[c?.period]||'待确认周期'} · ${Object.values(c?.filters||{}).join(' / ')||'全店'}${c?.as_of?' · '+clock(c.as_of):''}`}
function setContext(c,text){pendingContext=c;$('#context-chip').innerHTML=c?`<div class="context"><span>已带入：${esc(contextText(c))}</span><button data-action="clear-context" aria-label="清除数据范围">✕</button><div class="context-actions"><button data-action="context-fact">${c.kind==='ads'?'查投流数据':'查销售额'}</button><button data-action="context-cause">${c.kind==='ads'?'查与门店销售额的关系':'查涨跌原因'}</button></div></div>`:'';if(text)$('#chat-input').value=text;sizeComposer();if(c)focusComposer()}
async function refreshState(){state=await api('/api/state');$('#scenario').innerHTML=options(state.scenarios,state.scenario);$('#clock').value=clock(state.minute);$('#store-name').textContent=state.store_name;syncWorkspace()}
function table(rows,quality='ok',click=false){return `<div class="table-wrap"><table><thead><tr><th>切片</th><th>本期金额</th><th>可比金额</th><th>变化额</th><th>贡献度</th>${click?'<th><span class="sr-only">查看方式</span></th>':''}</tr></thead><tbody>${rows.map(r=>`<tr><td>${click?`<button data-slice="${esc(r.name)}">${esc(r.name)}</button>`:esc(r.name)}</td><td>${cash(r.actual)}</td><td>${cash(r.baseline)}</td><td>${quality==='ok'?delta(r.delta):'待同步'}</td><td>${quality==='ok'?pct(r.score):'—'}${r.score<0?'<small>抵消项</small>':''}</td>${click?`<td><button class="quiet" data-table-context="${esc(r.name)}">问助手</button></td>`:''}</tr>`).join('')}</tbody></table></div>`}
function groupsHtml(groups,click=true){return `<div class="summary-grid">${groups.map(g=>`<div class="mini"><h3>${esc(g.label)}</h3>${g.rows.map(r=>`<${click?'button':'div'} class="mini-line" ${click?`data-context-dim="${g.key}" data-name="${esc(r.name)}"`:''} style="width:100%;text-align:left"><span>${esc(r.name)}<small>${delta(r.delta)}</small></span><b>${pct(r.score)}</b></${click?'button':'div'}>`).join('')}</div>`).join('')}</div>`}
function eventsHtml(rows){return rows?.length?rows.map(e=>`<div class="fact"><b>${esc(e.payload?.fact||e.note)}</b><small>${esc(e.source)} · ${esc(e.day)} ${clock(e.start_minute)}—${clock(e.end_minute)} · ${esc(e.category)} / ${esc(e.channel)} · ${e.aligned?'窗口重叠':'窗口错开'}</small>${e.source==='店主确认'&&e.status==='active'?`<button class="quiet" data-resolve="${e.id}">记录恢复</button>`:''}</div>`).join(''):'<p class="muted">没有登记不代表现场正常。可以直接向助手补充。</p>'}
function traces(rows){return `<details><summary>工具记录 · ${rows.length} 次</summary>${rows.map(t=>`<details><summary>${esc(t.tool)} · ${t.status==='ok'?'成功':'失败'}</summary><pre>${esc(JSON.stringify({arguments:t.arguments,result:t.result},null,2))}</pre></details>`).join('')}</details>`}
function steps(nodes){return `<div class="steps">${nodes.map((n,i)=>`<div class="step ${n.status!=='completed'?'wait':''}"><b>${i+1}. ${esc(n.name)}</b>${({completed:'完成',awaiting_input:'等待补充',degraded:'待补数据'})[n.status]||esc(n.status)}</div>`).join('')}</div>`}
let boardFetchSequence=0,boardReads=0,lastBoardRefresh=0;
async function refreshBoard(){
    const sequence=++boardFetchSequence;
    const requestedPeriod=period, scenario=state.scenario, minute=state.minute;
    boardReads++;
    lastBoardRefresh=Date.now();
    try{
        const next=await api('/api/dashboard?period='+encodeURIComponent(requestedPeriod));
        if(sequence!==boardFetchSequence||period!==requestedPeriod||state.scenario!==scenario||
            state.minute!==minute||next.sales.scenario!==scenario||next.snapshot.as_of!==minute)return false;
        dash=next;
        const focusedId=document.activeElement?.id;
        $('#dashboard').innerHTML=boardHtml(next);
        if(['board-refresh-interval','board-compare','dimension'].includes(focusedId)){
            document.getElementById(focusedId)?.focus({preventScroll:true});
        }
        renderDimension();
        renderAds();
        return true;
    }finally{
        boardReads--;
    }
}

function refreshBoardWhenDue(){
    if(workspacePage!=='board'||!state||!boardRefreshSeconds||boardReads||busy||$('#modal').open||
        document.visibilityState!=='visible')return;
    if(Date.now()-lastBoardRefresh>=boardRefreshSeconds*1000)refreshBoard().catch(()=>{});
}

function renderDimension(){
    let rows=dash.sales.dimensions[dimension].filter(row=>row.orders>0);
    if(dimension==='category2' && parent!=='全部'){
        const names=new Set(state.products.filter(p=>p.category1===parent).map(p=>p.category2));
        rows=rows.filter(row=>names.has(row.name));
    }
    const byVolume=['product','category1','category2'].includes(dimension);
    const order=byVolume?'units':'orders';
    rows.sort((a,b)=>dimension==='hour'?parseInt(a.name)-parseInt(b.name):b[order]-a[order]||b.actual-a.actual);
    const quantity=row=>{
        const other=row.units-row.drink_units;
        return [row.drink_units?`${row.drink_units} 杯`:'',other?`${other} 件`:''].filter(Boolean).join(' / ');
    };
    const content=rows.map(row=>`<tr><th scope="row">${dimension==='category1'?
        `<button data-slice="${esc(row.name)}">${esc(row.name)} ›</button>`:esc(row.name)}</th>
        <td>${cash(row.actual)}</td><td>${quantity(row)}</td><td>${row.orders} 单</td>
        <td><button class="conclusion-link" data-table-context="${esc(row.name)}" aria-label="问助手：${esc(row.name)}">问助手</button></td></tr>`).join('');
    $('#dimension-table').innerHTML=rows.length?`<div class="table-wrap"><table class="trade-table"><thead>
      <tr><th>${esc(state.dimensions[dimension])}</th><th>净销售额</th><th>售出</th><th>成交</th>
      <th><span class="sr-only">查看方式</span></th></tr></thead><tbody>${content}</tbody></table></div>`:
      `<p class="muted">${dash.sales.quality==='delayed'?'该范围暂无可用成交记录，交易仍在同步。':'该范围暂无成交记录。'}</p>`;
}

function renderAds(){
    const rows=[...dash.ads.groups[adDimension]].filter(row=>row.spend || row.actual)
        .sort((a,b)=>b.spend-a.spend);
    if(!rows.length){
        $('#ad-table').innerHTML='<p class="muted">暂无当期完整小时的投放记录。</p>';
        return;
    }
    $('#ad-table').innerHTML=`<div class="table-wrap"><table><thead><tr>
      <th>${adDimension==='plan'?'计划':'素材'}</th><th>花费</th><th>平台转化</th><th>每次转化花费</th>
      <th>广告归因售券额</th><th>平台投产比</th></tr></thead><tbody>${rows.map(row=>`<tr>
        <td><button data-ad-unit="${esc(row.name)}">${esc(row.name)}</button></td>
        <td>${cash(row.spend)}</td><td>${row.conversions}<small>${row.clicks} 次点击</small></td>
        <td>${row.conversions?cash(row.spend/row.conversions):'—'}</td>
        <td>${cash(row.actual)}</td><td>${row.roas==null?'—':row.roas.toFixed(2)}</td></tr>`).join('')}
      </tbody></table></div>`;
}

const scopedConversations={};
let currentChatScope;
function chatScope(){return workspacePage==='wind'&&windMode==='public'?'public':'demo'}
function chatQuery(separator='?'){return separator+'scope='+chatScope()}
async function initChat(){
    const scope=chatScope();
    if(currentChatScope!==scope){
        if(currentChatScope)scopedConversations[currentChatScope]=conversationId;
        conversationId=scopedConversations[scope]||null;
        conversation=null;
        currentChatScope=scope;
        setContext(null);
        $('#chat-input').value='';
        sizeComposer();
    }
    const rows=await api('/api/conversations'+chatQuery());
    if(conversationId&&!rows.some(r=>r.id===conversationId))conversationId=null;
    if(!conversationId&&rows.length)conversationId=rows[0].id;
    const next=conversationId?await api('/api/conversation?id='+encodeURIComponent(conversationId)+chatQuery('&')):
        await api('/api/chat/new',{scope});
    if(scope!==chatScope())return;
    conversation=next;
    conversationId=conversation.thread.id;
    renderChat(true);
    const opening=conversation.messages.at(-1);
    if(opening?.payload.delivery_opening){
        const area=$('#messages'), card=document.getElementById(opening.id);
        area.scrollTop+=card.getBoundingClientRect().top-area.getBoundingClientRect().top-6;
    }
}
async function refreshChat(scroll=false,force=false){
    const threadId=conversationId,previous=conversation;
    if(!threadId)return;
    const next=await api('/api/conversation?id='+encodeURIComponent(threadId)+chatQuery('&'));
    if(threadId!==conversationId||previous!==conversation)return;
    const changed=next.messages.at(-1)?.id!==previous?.messages.at(-1)?.id||
        next.thread.active_task!==previous?.thread.active_task;
    if(scroll||force||changed){
        const marker=previous?.messages.at(-1)?.id;
        const priorIds=new Set(previous?.messages.map(message=>message.id));
        const proactive=previous?.thread.id===threadId && marker && next.messages.some(
            message=>message.role==='assistant'&&!priorIds.has(message.id)&&['poll','daily'].includes(message.kind));
        conversation=next;
        renderChat(scroll);
        if(proactive&&!busy)animateAssistant('proactive',2500);
    }
}
function diagnosisHtml(m){
    const r=m.result;
    if(!r)return '<p>诊断记录暂不可用。</p>';
    const latest=m.case?.revision===r.version;
    const brief=r.brief_answer;
    const merchandising=merchandisingReviewHtml(r.merchandising);
    const scope=r.status==='awaiting_scope'&&latest
        ?`<div class="chips">${Object.entries(state.periods).map(([k,v])=>`<button data-scope="${k}" data-msg="${m.id}">${esc(v)}</button>`).join('')}</div>`:'';
    const question=r.question&&r.status!=='awaiting_scope'&&latest
        ?`<div class="notice"><b>${esc(r.question)}</b></div><div class="chips">${(r.options||[]).map(x=>`<button data-reply="${esc(x)}" data-msg="${m.id}">${esc(x)}</button>`).join('')}</div>`:'';
    const actions=(m.actions||[]).map(action=>`<div class="action"><b>${esc(action.title)}</b>
        <p>${esc(action.owner)} · ${esc(action.due)} · ${labels[action.status]}</p>
        <p>复查 ${esc(action.success_metric)}</p>
        ${action.note?`<p>${esc(action.note)}</p>`:''}
        ${latest?`<button class="quiet" data-follow-action="${action.id}" data-msg="${m.id}">记录结果</button>
            ${action.status==='done'?`<button class="quiet" data-verify-action="${action.id}">比较执行前后</button>`:''}`:''}</div>`).join('');
    return `<div class="row"><span class="pill">${labels[r.status]}</span><small class="${latest?'muted':'old-version'}">v${r.version}${latest?'':' · 已有新版本'}</small></div>
        ${brief?`<div class="diagnosis-brief"><p><strong>${esc(brief.conclusion)}</strong></p>
            <p><b>建议</b> ${esc(brief.suggestion)}</p>
            <p><b>待验证</b> ${esc(brief.uncertainty)}</p>
            <p class="source-note">${esc(brief.evidence)}</p></div>`:`<p>${esc(m.text)}</p>`}
        ${scope}${question}
        ${merchandising?`<details><summary>新品与活动明细</summary>${merchandising}</details>`:''}
        ${actions?`<details><summary>行动与复查记录</summary>${actions}</details>`:''}
        ${r.version>1?'<p class="comparison">已用新证据复核同一诊断。</p>':''}
        <div class="message-links"><button data-evidence="${m.id}">看证据与取证过程</button>
            ${latest&&r.status!=='awaiting_scope'?`<button data-correct="${m.id}">补充 / 更正</button>
            <button data-recheck="${m.id}">重新取证</button>`:''}
            <button data-export="${m.id}">导出</button></div>`;
}
function dailyHtml(m){if(m.result?.workflow_version)return window.renderClosingReport(m);const r=m.result,s=r.sales;return `<h3>${r.period==='yesterday'?'昨日完整晚报':'今日经营简报'}</h3><p>${esc(m.text)}</p><div class="report-amount">${cash(s.actual)}<small>${s.quality==='ok'?`较可比 ${delta(s.delta)} · ${pct(s.pct)}`:'数据未完整，暂不归因'}</small></div>${s.quality==='ok'?(r.groups.find(g=>g.key==='category1')?.rows||[]).slice(0,3).map(x=>`<div class="mini-facts">${esc(x.name)} <b>${delta(x.delta)}</b><small>金额贡献 ${pct(x.score)}，不代表已证明原因</small></div>`).join(''):'<p class="muted">先恢复来源，再判断经营情况。</p>'}<p>${esc(r.forecast.text)}</p><details><summary>晚报如何生成</summary>${steps(r.nodes)}<p class="source-note">${esc(r.forecast.basis)}</p></details><p><b>${r.period==='yesterday'?'昨天':'今天'}有什么特别情况？</b></p><div class="chips">${r.options.map(x=>`<button data-daily-fact="${esc(x)}" data-msg="${m.id}">${esc(x)}</button>`).join('')}</div>${r.events.rows?.some(e=>e.source==='店主确认')?'<p class="source-note">已纳入店主补充的现场事实。</p>':''}<div class="message-links"><button data-report-diagnosis="${m.id}">继续查原因</button><button data-evidence="${m.id}">看数据与工作流</button></div>`}
const avatarText = {
    idle: '在线 · 随时可提问', scanning: '正在后台检查异常',
    listening: '收到你的问题，正在核对', answering: '已整理好本次回复', proactive: '有一条经营提醒'
};
let avatarTimer, seenProactiveActivity='', readingProactiveActivity=false;

function animateAssistant(mode, duration=0){
    clearTimeout(avatarTimer);
    const avatar=$('#assistant-avatar');
    avatar.className='avatar '+mode;
    $('#assistant-state').textContent=avatarText[mode];
    if(duration)avatarTimer=setTimeout(()=>animateAssistant('idle'),duration);
}

function focusComposer(){
    showAssistant();
    $('#chat-input').focus({preventScroll:true});
}
function sizeComposer(){
    const input=$('#chat-input');
    input.style.height='28px';
    input.style.height=Math.min(88,input.scrollHeight)+'px';
}

function messageBody(m){
    const cards={diagnosis:diagnosisHtml,daily:dailyHtml,poll:pollHtml,
        fact_query:factQueryHtml,checklist_draft:checklistHtml};
    let body=cards[m.kind]?cards[m.kind](m):`<p>${esc(m.text)}</p>`;
    if(m.kind==='welcome'&&chatScope()!=='public')body='<p>需要看销售额、查异动原因，或记录今天的现场情况？我可以帮你。</p>';
    if(m.kind==='diagnosis'&&m.payload.task_id)body+=messageActions(m);
    if(m.kind==='memory')body+=`<p class="muted">当前匹配 ${m.payload.ids.length} 条有效记忆。</p><button class="quiet" data-action="memory">查看经营记忆</button>`;
    if(m.kind==='memory_draft')body+=`<button class="quiet" data-memory-draft="${esc(m.id)}">确认记忆内容</button>`;
    if(m.kind==='fact_draft')body+=`<button class="quiet" data-fact-draft="${m.id}">补齐范围并记下</button>`;
    if(m.kind==='clarification')body+=`<button class="quiet" data-confirm-draft="${m.id}">核对范围并保存补充</button>`;
    if(m.role==='user'&&m.payload.context?.period)body+=`<p class="source-note">${esc(contextText(m.payload.context))}</p>`;
    return body;
}

function renderChat(scroll=false){
    taskHeader();
    const area=$('#messages'), oldScroll=area.scrollTop;
    const nearBottom=area.scrollHeight-oldScroll-area.clientHeight<100;
    const rows=conversation.messages.slice(-messageLimit);
    const older=rows.length<conversation.messages.length?'<button data-action="older" class="quiet">查看更早的对话</button>':'';
    area.innerHTML=older+rows.map(m=>`<article class="message ${m.role} ${m.kind==='poll'?'proactive-message':''}" id="${esc(m.id)}">
        <div class="sender">${m.role==='user'?'你':'经营助手'}<time>${esc(m.created_at.slice(11,16))}</time></div>
        <div class="${m.role==='user'?'user-bubble':'body'}">${messageBody(m)}</div></article>`).join('');
    area.scrollTop=scroll||nearBottom?area.scrollHeight:oldScroll;
}

async function sendChat(data,{preserveComposer=false}={}){
    if(busy)throw Error('助手正在处理上一条消息');
    busy=true;
    showAssistant();
    animateAssistant('listening');
    $('#send').disabled=true;
    const input=$('#chat-input'), saved=input.value;
    const area=$('#messages'), pending=document.createElement('div');
    pending.innerHTML=`<article class="message user"><div class="sender">你</div><div class="user-bubble"><p>${esc(data.text||'继续处理')}</p></div></article>
        <div class="thinking">正在核对 <span aria-hidden="true">···</span></div>`;
    area.append(pending);
    area.scrollTop=area.scrollHeight;
    let replied=false;
    try{
        conversation=await api('/api/chat',{conversation_id:conversationId,scope:chatScope(),...data});
        conversationId=conversation.thread.id;
        if(!preserveComposer){
            if(input.value===saved)input.value='';
            setContext(null);
        }
        renderChat(true);
        animateAssistant('answering',1800);
        replied=true;
        if(['reply','fact'].includes(data.command))await refreshBoard().catch(e=>toast(e.message));
    }catch(e){
        input.value=saved;
        sizeComposer();
        pending.remove();
        throw e;
    }finally{
        busy=false;
        $('#send').disabled=false;
        if(!replied)animateAssistant('idle');
    }
}

async function checkProactiveActivity(){
    if(!state||readingProactiveActivity||busy||chatScope()==='public'||document.visibilityState!=='visible')return;
    readingProactiveActivity=true;
    const scenario=state.scenario;
    try{
        const activity=await api('/api/proactive/activity?scenario='+encodeURIComponent(scenario));
        if(state.scenario!==scenario||busy||chatScope()==='public'||!activity.id)return;
        const event=activity.id+':'+activity.phase;
        if(event===seenProactiveActivity)return;
        seenProactiveActivity=event;
        if(activity.phase==='running'){
            animateAssistant('scanning');
        }else{
            if($('#assistant-avatar').classList.contains('scanning'))animateAssistant('idle');
            if(activity.phase==='finished')await refreshChat();
        }
    }catch{}finally{readingProactiveActivity=false}
}
function factType(text){return /暂停接单|停止接单|关了接单/.test(text)?'channel_pause':/正常接单/.test(text)?'none':/正常|没(有)?缺|没有停售/.test(text)?'supply_clear':/记不清|跳过|不知道/.test(text)?'unknown':/无特别|没异常/.test(text)?'none':/缺料|缺货|停售/.test(text)?'supply':/优惠/.test(text)?'promotion':/周边/.test(text)?'district':'unknown'}
function factForm({message=null,type='unknown',note='',report=null,poll=null}={}){const r=message?.result,s=r?.sales,trigger=r?.evidence?.find(e=>e.type==='stock_warning'&&e.aligned),day=s?.scope.current.at(-1)||report?.sales.scope.current.at(-1)||poll?.result?.sales?.scope?.current?.at(-1)||state.day,start=Math.max(s?.scope.start||report?.sales.scope.start||poll?.result?.sales?.scope?.start||Math.max(480,state.minute-60),trigger?.start_minute||0),end=Math.min(s?.scope.end||report?.sales.scope.end||poll?.result?.sales?.scope?.end||Math.max(481,state.minute),trigger?.end_minute||1440);const cat=trigger?.category||(type==='supply'?'鲜果饮品':'全部'),channel=r?.clarification?.scope?.channel||trigger?.channel||'全部';
modal(message?'补充这一诊断的现场事实':'告诉助手现场发生了什么',`<form id="fact-form" data-msg="${message?.id||''}" data-report="${report?.period||''}" data-poll-task="${esc(poll?.payload?.task_id||'')}"><p class="muted">${message?`这条补充会更新同一诊断 v${r.version}，不用重问一次。`:'保留你的原话、日期与影响范围，作为后续取证依据。'}</p><div class="form-grid"><label>发生了什么<select name="type">${options({supply:'已发生缺料 / 商品停售',supply_clear:'已核对：正常可售',channel_pause:'临时闭店 / 暂停接单',promotion:'线下优惠 / 活动',service:'出杯或服务问题',district:'周边活动 / 施工',none:'无特别情况',unknown:'记不清 / 跳过'},type)}</select></label><label>业务日期<input name="day" type="date" value="${day}" max="${state.day}" required></label><label>开始时间<input name="start" type="time" value="${clock(Math.min(start,end-1))}" required></label><label>结束 / 本次确认截至<input name="end" type="time" value="${clock(end)}" required></label><label>影响品类<select name="category">${listOptions(['全部',...state.categories],cat)}</select></label><label>影响渠道<select name="channel">${listOptions(['全部',...state.channels],channel)}</select></label></div><label>你的补充<textarea name="note" maxlength="1000" required placeholder="哪些商品、何时开始、现在是否已经恢复">${esc(note)}</textarea></label><p class="source-note">预填范围供你核对；不确定就选择“记不清”，不会被解释为现场正常。</p><div class="form-actions"><button type="button" class="outline" data-action="close">取消</button><button type="submit" class="primary">保存并继续对话</button></div></form>`)}
function investigationHtml(result){
    if(!result.investigation)return '';
    const types={triage:'快速定位',horizontal:'横向切分',vertical:'公式分解',verification:'证据核验'};
    const factors={paid_orders_effect:'支付订单数',ticket_paid_effect:'每单商品实收',refund_effect:'成功退款'};
    const graph=result.investigation.graph;
    const tree=graph.map((node,index)=>{
        const scope=Object.values(node.scope?.filters||{}).join(' / ')||'当前范围';
        const parent=node.parent_id?graph.findIndex(item=>item.id===node.parent_id)+1:null;
        const detail=node.result?.edge==='association'?' · 订单可跨切片，不能加总':'';
        return '<li>'+esc(types[node.type]||node.type)+' · '+esc(scope)+detail+
            '<br><small>'+esc(node.reason)+(parent?' · 上一步 '+parent:'')+'</small></li>';
    }).join('');
    const amounts=result.factor_decomposition.components.map(item=>
        '<li>'+esc(factors[item.factor])+' '+delta(item.effect)+'</li>').join('');
    return '<details open><summary>金额因素与调查路径</summary><ul>'+amounts+'</ul><ol>'+tree+'</ol><p>'+
        esc(result.investigation.stop_reason)+' · 其余待查切片 '+result.investigation.unexplored.length+'</p></details>';
}

function attributionSourcesHtml(result){
    const run=result.investigation;
    if(!run?.lanes)return '';
    const labels={ready:'已读取',observed:'有观测记录',context_only:'仅背景资料',missing:'当前无记录',
        partial:'部分来源可用',unavailable:'读取未完成',hybrid:'关键词与向量',keyword_fallback:'关键词'};
    const judgments={consistent:'方向相符',conflicting:'方向冲突',context:'同期参照',
        insufficient:'证据不足',outside_window:'观察窗之外'};
    const external=Object.values(run.lanes.external.topics).map(topic=>
        '<li>'+esc(topic.label)+' · '+esc(labels[topic.status])+
        ' <small>'+esc(topic.evidence_ref||'')+'</small></li>').join('');
    const checks=run.synthesis.checks.map(check=>{
        const event=result.evidence.find(e=>e.id===check.event_id);
        const active=check.result.active;
        const movement=active?' · 同窗净额变化 '+delta(active.delta_fen):'';
        return '<li>'+esc(event?.payload?.fact||check.event_id)+' · '+
            esc(judgments[check.result.judgment]||'待核对')+movement+
            ' <small>'+esc(check.evidence_ref||'')+'</small></li>';
    }).join('');
    return '<details><summary>内外因取证与交叉核验</summary><p>店内经营 · '+
        esc(labels[run.lanes.internal.status])+'　行业与门店资料 · '+esc(labels[run.lanes.knowledge.status])+
        '</p><ul>'+external+'</ul>'+(checks?'<p>同窗口核验</p><ul>'+checks+'</ul>':'')+'</details>';
}
function evidenceModal(m){const r=m.result,s=r.sales;modal(m.kind==='daily'?'晚报的数据与工作流':'这次诊断是怎样得出的',`${m.kind==='diagnosis'?`<p>${esc(r.summary||r.question)}</p>`:''}${steps(r.nodes||[])}${attributionSourcesHtml(r)}${investigationHtml(r)}${reactTraceHtml(r)}${s?.quality==='ok'?`<p class="source-note">范围：${s.scope.current.join('、')} ${clock(s.scope.start)}—${clock(s.scope.end)}；基线 ${s.baseline_dates.join('、')}。</p>${Object.entries(s.dimensions).map(([key,rows])=>`<details ${key==='category1'?'open':''}><summary>${state.dimensions[key]}的金额贡献</summary>${table(rows)}</details>`).join('')}${s.decomposition?`<p>均值分解：订单数量对应 ${delta(s.decomposition.order_effect)}；每单净额对应 ${delta(s.decomposition.aov_effect)}。两者只分解金额，不直接证明经营原因。</p>`:''}`:''}${(r.candidates||[]).map(c=>`<article class="candidate ${c.status}"><h3>${esc(c.title)} · ${labels[c.status]}</h3><p>${esc(c.fact)}</p><p>${esc(c.reason)}</p><small>证据：${[...c.evidence_ids,c.verification_ref].filter(Boolean).map(esc).join('、')}<br>反证条件：${esc(c.counterevidence)}</small></article>`).join('')}${r.memory_matches?.rows.length?`<details><summary>召回经验</summary>${r.memory_matches.rows.map(x=>`<p>${esc(x.title)} · ${esc(x.match)}，仅作查证参考。</p>`).join('')}</details>`:''}${diagnosisKnowledgeHtml(r)}${eventsHtml(r.evidence||r.events?.rows||[])}${r.ads?.groups?`<details><summary>同周期广告证据（独立口径）</summary><p>${esc(r.ads.note)}</p>${table(r.ads.groups.plan)}${table(r.ads.groups.creative)}</details>`:''}${traces(r.trace||[])}<p class="source-note">${m.kind==='daily'&&r.workflow_version?'模型状态：'+esc(r.model.status):r.investigation?.loop_trace?.some(x=>x.decision.selected_by==='validated_model')?'百炼参与决策':'规则取证'} · 经营与外部数据均为模拟</p>`)}
async function historyModal(){const rows=await api('/api/conversations'+chatQuery());modal('继续经营对话',rows.map(t=>`<button class="thread-button" data-thread="${t.id}">${esc(t.title)}<small>${t.updated_at.slice(0,16).replace('T',' ')}${t.id===conversationId?' · 当前对话':''}</small></button>`).join(''))}
const actions={
'shortcut-manager':()=>openShortcutManager(),'shortcut-add':()=>addShortcut(),
'shortcut-back':()=>renderShortcutManager(),'shortcut-more':toggleShortcutList,
'wind-shortcut-toggle':toggleWindShortcuts,
'wind-sources':showWindSources,'wind-favorites':showWindFavorites,'wind-source-chat':focusWindSourceChat,
'wind-refresh':refreshWind,
'wind-sections':showWindSections,'wind-add-section':addWindSection,'wind-clear-search':clearWindSearch,
'daily-settings':()=>window.openDailySchedule(),close:()=>$('#modal').close(),'toggle-chat':()=>document.body.classList.toggle('chat-open'),'clear-context':()=>setContext(null),
'refresh-board':async()=>{
    await refreshState();
    if(await refreshBoard()){
        $('[data-action="refresh-board"]')?.focus({preventScroll:true});
        toast('看板已更新');
    }
},
'proactive-settings':openProactiveSettings,
async advance(){
    if(busy)return;
    await api('/api/control',{minute:Math.min(1439,state.minute+15)});
    setContext(null);
    await refreshState();
    await refreshWorkspace();
    await refreshChat();
},
'ask-board-change':()=>sendChat({command:'diagnose',text:'帮我查查这段时间销售额变化的原因',
    context:{period:'hour',filters:{},as_of:dash.live_summary.scope.as_of}}),
'diagnose-sales-window':()=>sendChat({command:'diagnose',text:'帮我查查这段时间销售额变化的原因',
    context:{period,filters:{},as_of:dash.sales.scope.as_of}}),
'ask-service':(fromConclusion=false)=>{
    const asOf=fromConclusion?dash.live_summary?.scope.as_of:state.minute;
    return sendChat({command:'diagnose',text:'核对出杯、顾客反馈和退款，看看履约对销售额变化有什么影响',
        context:{period:fromConclusion?'hour':'today',as_of:asOf||state.minute,filters:{}}});
},
'ask-ads':()=>selectAdUnit(adDimension),
'review-launches':()=>sendChat({command:'ask',text:'复盘近28天的新品销售，哪些值得保留，下一款怎么开发？'}),
'review-offers':()=>sendChat({command:'ask',text:'复盘近28天优惠活动效果，哪些达标，下一轮活动怎么做？'}),
'ask-footfall':()=>sendChat({command:'ask',text:'未来一小时预计有多少到店客流？我该怎么准备？',
    context:{as_of:dash.footfall.as_of}}),
'footfall-evidence':()=>footfallEvidence(dash.footfall),
fact:()=>factForm(),memory:memoryModal,'memory-new':()=>openMemoryEditor(),knowledge:knowledgeModal,
history:historyModal,tasks:tasksModal,
'dashboard-context':()=>setContext({period,filters:{},as_of:dash.sales.scope.as_of},'这段时间全店净销售额是多少？'),
'context-fact':()=>sendContextQuestion('fact_query'),
'context-cause':()=>sendContextQuestion('diagnose'),
async 'new-chat'(){if(busy)return;conversation=await api('/api/chat/new',{scope:chatScope()});conversationId=conversation.thread.id;pendingContext=null;$('#context-chip').innerHTML='';$('#chat-input').value='';sizeComposer();renderChat(true);showAssistant()},
older(){messageLimit+=30;renderChat(false)},
'all-categories':async()=>{parent='全部';dimension='category1';await refreshBoard()},
baseline:()=>modal('看板统计口径',period==='hour'?`<dl class="kv-list">
  <dt>近一小时客流</dt><dd>模拟门口进店计数，每 5 分钟一组。重复进店可重复计数，记录在切片结束后约 2 分钟可见。</dd>
  <dt>历史同期</dt><dd>同星期几、同时段的进店计数中位数，至少需要四个有效样本。</dd></dl>`:`<dl class="kv-list">
  <dt>今日分时</dt><dd>各小时净销售额，最后一组截至当前销售数据时点。</dd>
  <dt>净销售额</dt><dd>已成交商品实收减成功退款。抖音团购按到店核销计入。</dd>
  <dt>每单净额</dt><dd>净销售额除以已成交订单数。</dd>
  <dt>历史同期</dt><dd>在此前四个同一星期几的同时间段中，选择销售额居中的代表日。${dash.sales.baseline_dates.length?
    '当前参照日为 '+esc(dash.sales.baseline_dates.join('、'))+'。':'当前缺少可比记录。'}</dd></dl>`),
async about(){const r=await api('/api/registry');modal('一张看板，一个经营助手',`<p>实时看板展示门店经营，经营风向汇总已发布的外部信息。晚报是助手的一条工作流；深度归因在对话中持续取证；经验在后台保存，随时追溯。</p><p>当前使用64个业务日及多种情境的模拟数据。支持确定性归因流程，主 Agent 和归因子 Agent 可调用百炼推理模型；不可用时使用规则兜底。</p><h3>技能</h3>${r.skills.map(s=>`<details><summary>${s.title}</summary><p>${s.checks.map(esc).join('；')}</p><p>反证：${esc(s.counter)}</p></details>`).join('')}<details><summary>工具与模型接口</summary><pre>${esc(JSON.stringify({tools:r.tools,model_slots:r.model_slots},null,2))}</pre></details>`)}
};
document.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b||b.disabled||b.type==='submit'&&b.closest('form'))return;b.disabled=true;try{
if(b.dataset.workspace)await openWorkspace(b.dataset.workspace);
if(b.dataset.shortcutRun)await runShortcut(b.dataset.shortcutRun);
if(b.dataset.shortcutCommand)await manageShortcut(b);
if(b.dataset.windSave)await toggleWindFavorite(b);
if(b.dataset.windPin||b.dataset.windUnpin)await editWindPin(b);
if(b.dataset.windConfigAction)changeWindSection(b);
if(b.dataset.windSourceAction)await changeWindSource({id:b.dataset.windSourceId,action:b.dataset.windSourceAction});
if(b.dataset.windOpen)showWindSource(itemById(b.dataset.windOpen));
if(b.dataset.windPlayer)openWindVideo(itemById(b.dataset.windPlayer));
if(b.dataset.windAsk)await askWind(itemById(b.dataset.windAsk));
if(b.dataset.windMessage)showWindSource(getMessage(b.dataset.windMessage)?.payload.result.data);
if(b.dataset.windDiagnosis)await analyzeWind(getMessage(b.dataset.windDiagnosis));
if(b.dataset.action)await actions[b.dataset.action]?.(b.classList.contains('conclusion-link'));
if(b.dataset.period){period=b.dataset.period;await refreshBoard()}
if(b.dataset.tradeWindow){
    if(period!==b.dataset.tradeWindow){
        period=b.dataset.tradeWindow;
        if(!await refreshBoard())return;
    }
    document.getElementById(b.dataset.tradeSection)?.scrollIntoView({block:'start'});
}
if(b.dataset.dim){dimension=b.dataset.dim;parent='全部';await refreshBoard()}
if(b.dataset.ad){adDimension=b.dataset.ad;await refreshBoard()}
if(b.dataset.adUnit)selectAdUnit(adDimension,b.dataset.adUnit);
if(b.dataset.launchTrend){
    launchTrendMode=b.dataset.launchTrend;
    $('#launch-performance').outerHTML=launchBoard(dash.merchandising.launches);
    $('[data-launch-trend][aria-pressed="true"]')?.focus({preventScroll:true});
}
if(b.dataset.launchReview)await sendChat({command:'diagnose',period:'month',
    text:'复盘新品「'+b.dataset.launchReview+'」的综合表现，是否值得保留，下一款怎么开发？',
    context:{filters:{product:b.dataset.launchReview},as_of:state.minute}});
if(b.dataset.offerReview)await sendChat({command:'ask',text:'复盘近28天「'+b.dataset.offerReview+'」优惠活动是否有效，下一次怎么做？',
    context:{as_of:state.minute}});
if(b.dataset.adPlan)selectAdUnit('plan',b.dataset.adPlan);
if(b.dataset.contextDim){
    if(['plan','creative'].includes(b.dataset.contextDim))selectAdUnit(b.dataset.contextDim,b.dataset.name);
    else selectSalesSlice(b.dataset.contextDim,b.dataset.name,'hour',dash.live_summary.scope.as_of,false);
}
if(b.dataset.slice){if(dimension==='category1'){parent=b.dataset.slice;dimension='category2';await refreshBoard()}else selectSalesSlice(dimension,b.dataset.slice,period,dash.sales.scope.as_of)}
if(b.dataset.scope){const m=getMessage(b.dataset.msg);await sendChat({command:'scope',text:'分析'+state.periods[b.dataset.scope],case_id:m.case.id,expected_version:m.result.version,period:b.dataset.scope})}
if(b.dataset.factScope){const m=getMessage(b.dataset.msg);await sendChat({command:'fact_query',text:state.periods[b.dataset.factScope],task_id:m.payload.task_id,period:b.dataset.factScope})}
if(b.dataset.reply){const m=getMessage(b.dataset.msg);factForm({message:m,type:factType(b.dataset.reply),note:b.dataset.reply})}
if(b.dataset.factDraft){const m=getMessage(b.dataset.factDraft);factForm({type:factType(m.payload.note),note:m.payload.note})}
if(b.dataset.correct)factForm({message:getMessage(b.dataset.correct)});
if(b.dataset.confirmDraft){const m=getMessage(b.dataset.confirmDraft);factForm({message:resultByCase(m.payload.case_id),type:factType(m.payload.note),note:m.payload.note})}
if(b.dataset.recheck){const m=getMessage(b.dataset.recheck);await sendChat({command:'recheck',text:'请用最新补充重新核验这次判断',case_id:m.case.id})}
if(b.dataset.evidence)evidenceModal(getMessage(b.dataset.evidence));
if(b.dataset.tableContext)selectSalesSlice(dimension,b.dataset.tableContext,period,dash.sales.scope.as_of);
if(b.dataset.factSource)factSourceModal(getMessage(b.dataset.factSource));
if(b.dataset.footfallSource)footfallEvidence(getMessage(b.dataset.footfallSource).payload.result.data);
if(b.dataset.factDiagnosis){
    const m=getMessage(b.dataset.factDiagnosis),r=m.payload.result;
    const sales=r.trace.find(row=>row.tool==='query_sales')?.result;
    await sendChat({command:'diagnose',text:'继续查这次净销售额涨跌的原因',
        source_task_id:m.payload.task_id,context:{period:r.query_spec.period,filters:r.query_spec.filters,as_of:sales?.scope?.as_of}});
}
if(b.dataset.pollTrace)await pollTraceModal(b.dataset.pollTrace);
if(b.dataset.pollFact)factForm({poll:getMessage(b.dataset.pollFact)});
if(b.dataset.pollDraft)await sendChat({command:'poll_draft',message_id:b.dataset.msg,event_id:b.dataset.pollDraft,text:'请生成这项核对清单'});
if(b.dataset.taskDetails)await taskModal(b.dataset.taskDetails);
if(b.dataset.jumpMessage){$('#modal').close();jumpToMessage(b.dataset.jumpMessage)}
if(b.dataset.resumeTask){
    if(busy)throw Error('助手正在处理上一条消息');
    conversation=await api('/api/chat',{conversation_id:conversationId,command:'resume_task',task_id:b.dataset.resumeTask});
    const message=conversation.messages.findLast(m=>m.role==='assistant'&&m.payload.task_id===b.dataset.resumeTask);
    $('#modal').close();setContext(null);$('#chat-input').value='';renderChat();
    if(message)jumpToMessage(message.id);
    focusComposer();
}
if(b.dataset.dailyFact){const m=getMessage(b.dataset.msg);factForm({type:factType(b.dataset.dailyFact),note:b.dataset.dailyFact,report:m.result})}
if(b.dataset.reportDiagnosis){const m=getMessage(b.dataset.reportDiagnosis);await sendChat({command:'diagnose',text:'继续查这份晚报的销售额变化原因',source_task_id:m.payload.task_id,context:{period:m.result.period,as_of:m.result.sales.scope.as_of}})}
if(b.dataset.pollDiagnosis){const m=getMessage(b.dataset.pollDiagnosis);await sendChat({command:'diagnose',text:'帮我查这次提醒的原因',source_task_id:m.payload.task_id,context:{period:'hour',filters:{},as_of:m.result.sales.scope.as_of}})}
if(b.dataset.resolve){await api('/api/fact/resolve',{id:b.dataset.resolve});await refreshBoard();toast('已记录恢复；是否带来销售恢复仍需观察')}
if(b.dataset.thread){if(busy)throw Error('助手正在处理上一条消息');setContext(null);$('#chat-input').value='';conversationId=b.dataset.thread;$('#modal').close();await refreshChat(true)}
if(b.dataset.maintain)openMemoryEditor(memories.find(x=>x.id===b.dataset.maintain));
if(b.dataset.memoryDraft)openMemoryEditor(null,getMessage(b.dataset.memoryDraft).payload);
if(b.dataset.memoryVersions)await openMemoryVersions(b.dataset.memoryVersions);
if(b.dataset.knowledgeArticle)await openKnowledgeArticle(b.dataset.knowledgeArticle,b.dataset.knowledgeHeading);
if(b.dataset.openCase){if(b.dataset.scenario!==state.scenario){await api('/api/control',{scenario:b.dataset.scenario});conversationId=null;await refreshState();await Promise.all([refreshWorkspace(),initChat(),refreshShortcuts().catch(e=>toast(e.message))])}$('#modal').close();await sendChat({command:'open_case',case_id:b.dataset.openCase,text:'查看这条经验的来源诊断'})}
if(b.dataset.verifyAction){
    const result=await api('/api/action/compare',{id:b.dataset.verifyAction,minutes:30});
    const comparison=result.status==='ok'?
        '<p>执行前 '+cash(result.before.net_fen)+' · 执行后 '+cash(result.after.net_fen)+'</p><p>'+esc(result.note)+'</p>':
        '<p>'+esc(result.reason)+'</p>';
    modal('行动前后各30分钟',comparison);
}
if(b.dataset.followAction){const m=getMessage(b.dataset.msg),a=m.actions.find(a=>a.id===b.dataset.followAction);modal('向助手反馈行动结果',`<form id="action-form" data-id="${a.id}"><p>${esc(a.title)}</p><p class="source-note">停止条件：${esc(a.stop_rule)}</p><label>执行状态<select name="status">${options({pending:'待执行',done:'已完成',stopped:'已停止'},a.status)}</select></label><label>实际发生了什么<textarea name="note" required placeholder="做了什么、观察到什么；尚未验证效果请说明">${esc(a.note)}</textarea></label><button class="primary" type="submit">保存执行记录</button></form>`)}
if(b.dataset.export){const m=getMessage(b.dataset.export),url=URL.createObjectURL(new Blob([JSON.stringify(m,null,2)],{type:'application/json'})),a=document.createElement('a');a.href=url;a.download=m.payload.case_id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
}catch(e){toast(e.message)}finally{b.disabled=false}});
document.addEventListener('change',async e=>{
    const field=e.target;
    try{
        if(field.id==='wind-days'){windDays=Number(field.value);await refreshWind();$('#wind-days')?.focus()}
        if(field.id==='board-refresh-interval'){
            setBoardRefresh(Number(field.value));
            lastBoardRefresh=Date.now();
            toast(boardRefreshSeconds?'已更新看板自动刷新间隔':'已关闭看板自动刷新');
        }
        if(field.id==='scenario'||field.id==='clock'){
            if(busy){await refreshState();return}
            if(field.id==='scenario'){
                await api('/api/control',{scenario:field.value});
                conversationId=null;
                parent='全部';
                $('#chat-input').value='';
            }else{
                const [h,m]=field.value.split(':').map(Number);
                await api('/api/control',{minute:h*60+m});
            }
            setContext(null);
            await refreshState();
            await refreshWorkspace();
            if(field.id==='scenario')await initChat();
            else await refreshChat();
        }
        if(field.id==='dimension'){
            const wasNested=parent!=='全部';
            dimension=field.value;
            parent='全部';
            if(wasNested)await refreshBoard();
            else renderDimension();
        }
        if(field.id==='board-compare'){
            showSalesComparison=field.checked;
            $('#board-sales-chart').innerHTML=trendChart(dash.trends,period,showSalesComparison);
        }
    }catch(error){
        toast(error.message);
        await refreshState();
    }
});
document.addEventListener('input',e=>{
    if(e.target.id==='memory-search')renderMemories();
    if(e.target.id==='wind-search-query')windSearchDraft=e.target.value;
});
document.addEventListener('change',e=>{
    if(e.target.id==='memory-kind-filter')renderMemories();
    if(e.target.id==='knowledge-category')searchKnowledgeForm(e.target.form).catch(error=>toast(error.message));
    if(e.target.form?.id==='memory-form')syncMemoryForm();
});
document.addEventListener('submit',async e=>{const f=e.target;if(!['chat-form','fact-form','memory-form','action-form','proactive-settings-form','wind-source-form','wind-search-form','wind-config-form','shortcut-form','knowledge-search-form'].includes(f.id))return;e.preventDefault();const b=e.submitter||f.querySelector('button[type="submit"]');if(b)b.disabled=true;try{
if(f.id==='proactive-settings-form'){
    await api('/api/proactive/settings',{enabled:f.elements.enabled.value==='on',
        interval_minutes:f.elements.interval.valueAsNumber});
    await openProactiveSettings();
    toast('主动提醒设置已保存');
}
if(f.id==='chat-form')await sendChat({command:'ask',text:$('#chat-input').value,
    context:{...(pendingContext||{}),...(workspacePage==='wind'?{wind_workspace:true}:{})}});
if(f.id==='shortcut-form')await saveShortcut(f);
if(f.id==='wind-search-form'){
    if(b?.value==='search')await searchWind(f.elements.query.value);
    else await askWindSearch();
}
if(f.id==='wind-config-form')await saveWindSections();
if(f.id==='wind-source-form'){
    await changeWindSource({action:'add',...Object.fromEntries(new FormData(f))});
    f.reset();
}
if(f.id==='fact-form'){const data=Object.fromEntries(new FormData(f));for(const k of ['start','end']){const [h,m]=data[k].split(':').map(Number);data[k]=h*60+m}const m=f.dataset.msg?getMessage(f.dataset.msg):null;await sendChat({...data,command:m?'reply':'fact',text:data.note,...(m?{case_id:m.case.id,expected_version:m.result.version}:{report_period:f.dataset.report||null,source_task_id:f.dataset.pollTask||null})});$('#modal').close()}
if(f.id==='memory-form')await saveMemoryForm(f);
if(f.id==='knowledge-search-form')await searchKnowledgeForm(f);
if(f.id==='action-form'){await api('/api/action',{...Object.fromEntries(new FormData(f)),id:f.dataset.id});$('#modal').close();await refreshChat(false,true);toast('执行结果已保存；不自动当作因果验证')}
}catch(e){toast(e.message)}finally{if(b)b.disabled=false}});
$('#chat-input').addEventListener('input',sizeComposer);
$('#chat-input').addEventListener('keydown',e=>{
    if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){
        e.preventDefault();
        if(!busy)$('#chat-form').requestSubmit();
    }
});
async function boot(){try{await refreshState();await Promise.all([refreshWorkspace(),initChat(),refreshShortcuts().catch(e=>toast(e.message))])}catch(e){$(workspacePage==='wind'?'#wind-panel':'#dashboard').innerHTML=`<div class="error">${esc(e.message)}<p>请先启动本地服务，再刷新页面。</p></div>`}}
syncWorkspace();
window.addEventListener('popstate',()=>{
    openWorkspace(new URLSearchParams(location.search).get('view')==='wind'?'wind':'board',false).catch(error=>toast(error.message));
});
boot();
setInterval(refreshBoardWhenDue,1000);
setInterval(checkProactiveActivity,4000);
setInterval(async()=>{
    if(busy||$('#modal').open||document.visibilityState!=='visible')return;
    try{
        if(workspacePage==='wind')await refreshWind();
        await refreshChat();
    }catch{}
},30000);
