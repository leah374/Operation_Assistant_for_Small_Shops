'use strict';

const memoryLabels={daily:'现场事实',diagnosis:'归因经验',goal:'经营目标',preference:'提醒偏好',followup:'待跟进'};
const ownerMemoryTypes={goal:memoryLabels.goal,preference:memoryLabels.preference,followup:memoryLabels.followup};
const memoryOpenEnd='9999-12-31';

function memoryState(row,content) {
    if(row.status==='completed')return '已复查';
    if(['archived','retracted'].includes(row.status))return labels[row.status]||row.status;
    if(row.valid_until<state.day)return '已过期';
    if(row.valid_from>state.day)return '待生效';
    if(row.kind==='followup'){
        const due=content.due_day<state.day||(content.due_day===state.day&&content.due_minute<=state.minute);
        return due?'待复查':'待到期';
    }
    if(row.kind==='daily'&&content.resolution)return '已恢复';
    return labels[row.status]||row.status;
}

async function memoryModal() {
    const [rows,profile]=await Promise.all([api('/api/memories'),api('/api/memory/profile')]);
    memories=rows;
    modal('经营记忆', `<p class="muted">保存店主确认的情况、目标和复查安排。归因经验保留证据和适用范围。</p>
      ${profile?`<details><summary>门店档案 · ${esc(profile.name)}</summary>
        <p>${esc(profile.region)} · ${clock(profile.opens)}–${clock(profile.closes)} · ${esc(profile.timezone)}</p>
        <p>${esc(profile.channels.join(' / '))}</p></details>`:''}
      <div class="row chips"><button class="primary" data-action="memory-new">新建记忆</button>
      <button class="outline" data-action="knowledge">经营知识库</button></div>
      <div class="form-grid"><input id="memory-search" class="memory-search" placeholder="搜门店记忆" aria-label="搜索经营记忆">
      <select id="memory-kind-filter" class="memory-search" aria-label="记忆类型">${options({all:'全部类型',...memoryLabels},'all')}</select></div>
      <div id="memory-list" class="memory-grid"></div>`);
    renderMemories();
}

function renderMemories() {
    const query=$('#memory-search').value.trim().toLowerCase();
    const kind=$('#memory-kind-filter').value;
    $('#memory-list').innerHTML=memories.filter(m=>(kind==='all'||kind===m.kind)&&(m.title+m.content).toLowerCase().includes(query)).map(m=>{
        const content=JSON.parse(m.content);
        const scope=[m.category,content.scope?.channel].filter(field=>field&&field!=='全部').join(' / ')||'全店';
        return `<article class="card">
          <p class="muted">${esc(memoryLabels[m.kind])} · v${m.version} · ${m.scenario==='store'?'全门店设置':esc(state.scenarios[m.scenario])}</p>
          <h3>${esc(m.title)}</h3><span class="pill">${esc(memoryState(m,content))}</span>
          <p>${esc(content.summary||content.fact)}</p>
          <p class="source-note">${esc(scope)} · ${m.valid_until===memoryOpenEnd?'长期有效':'有效至 '+esc(m.valid_until)}
          ${content.due_day?'<br>复查时间 '+esc(content.due_day)+' '+clock(content.due_minute):''}
          ${content.outcome||content.review_note||content.verification?'<br>'+esc(content.outcome||content.review_note||content.verification):''}</p>
          <div class="chips">${m.status==='retracted'?'':`<button data-maintain="${esc(m.id)}">维护记忆</button>`}
          ${m.version>1?`<button data-memory-versions="${esc(m.id)}">版本记录</button>`:''}
          ${m.kind==='diagnosis'?`<button data-open-case="${esc(m.source_id)}" data-scenario="${esc(m.scenario)}">在助手中查看来源</button>`:''}</div>
        </article>`;
    }).join('')||'<div class="empty">这个范围还没有匹配的记忆。</div>';
}

function syncMemoryForm() {
    const f=$('#memory-form');
    const due=f?.querySelector('[data-followup-fields]');
    if(!due)return;
    const selected=f.elements.kind.value;
    due.hidden=due.disabled=selected!=='followup';
    const outcome=f.querySelector('[data-followup-result]');
    if(outcome){
        outcome.hidden=f.elements.status.value!=='completed';
        outcome.querySelector('textarea').required=!outcome.hidden;
    }
}

function openMemoryEditor(row=null,draft={}) {
    const content=row?JSON.parse(row.content):{};
    const kind=row?.kind||draft.kind||'goal';
    const owner=kind in ownerMemoryTypes;
    const stateOptions=kind==='diagnosis'?{tentative:'待复核',active:'有效线索',verified:'已人工核验',archived:'停用'}:
        kind==='followup'?{active:'待跟进',completed:'已复查',archived:'停用'}:{active:'有效',archived:'停用'};
    const active=row?.status||'active';
    const end=row?.valid_until===memoryOpenEnd?'':row?.valid_until||'';
    const data=row?`data-id="${esc(row.id)}" data-version="${row.version}"`:'';
    modal(row?'维护记忆':'新建经营记忆',`<form id="memory-form" ${data}>
      ${owner?`<div class="form-grid">
        <label>类型${row?`<input type="hidden" name="kind" value="${esc(kind)}"><p>${esc(memoryLabels[kind])}</p>`:`<select name="kind">${options(ownerMemoryTypes,kind)}</select>`}</label>
        <label>标题<input name="title" maxlength="60" required value="${esc(row?.title||draft.note?.slice(0,24)||'')}"></label>
        <label>品类<select name="category">${listOptions(['全部',...state.categories],row?.category||'全部')}</select></label>
        <label>渠道<select name="channel">${listOptions(['全部',...state.channels],content.scope?.channel||'全部')}</select></label>
        <label>有效起始日<input type="date" name="valid_from" value="${esc(row?.valid_from||state.day)}" required></label>
        <label>有效结束日（选填）<input type="date" name="valid_until" value="${esc(end)}"></label>
      </div>
      <label>内容<textarea name="note" required maxlength="1000">${esc(content.summary||draft.note||'')}</textarea></label>
      <fieldset data-followup-fields class="form-grid" hidden disabled>
        <legend>复查安排</legend>
        <label>复查日期<input name="due_day" type="date" required value="${esc(content.due_day||state.day)}"></label>
        <label>复查时点<input name="due_time" type="time" required value="${content.due_minute==null?'18:00':clock(content.due_minute)}"></label>
        <label>验证指标<input name="verify_metric" maxlength="200" value="${esc(content.verify_metric||'')}" placeholder="例如：相同渠道净销售额、订单和退款"></label>
      </fieldset>`:`<h3>${esc(row.title)}</h3>
      <p>${esc(content.summary||content.fact)}</p>
      <div class="form-grid"><label>有效结束日<input type="date" name="valid_until" required value="${esc(end)}"></label></div>
      <label>核验说明<textarea name="note" maxlength="1000">${esc(content.review_note||'')}</textarea></label>`}
      ${row?`<label>状态<select name="status">${options(stateOptions,active)}</select></label>`:''}
      ${row&&kind==='followup'?`<label data-followup-result hidden>复查结果<textarea name="outcome" maxlength="1000">${esc(content.outcome||'')}</textarea></label>`:''}
      <p id="memory-form-error" class="notice" role="alert" hidden></p>
      <div class="chips"><button class="primary" type="submit">保存记忆</button><button type="button" class="outline" data-action="memory">返回</button></div></form>`);
    syncMemoryForm();
}

async function saveMemoryForm(form) {
    const data=Object.fromEntries(new FormData(form));
    try{
        await api('/api/memory',{...data,...(form.dataset.id?{id:form.dataset.id,expected_version:Number(form.dataset.version)}:{})});
        await memoryModal();
        toast('经营记忆已保存');
    }catch(error){
        $('#memory-form-error').textContent=error.message;
        $('#memory-form-error').hidden=false;
    }
}

async function openMemoryVersions(id) {
    const rows=await api('/api/memory/versions?id='+encodeURIComponent(id));
    modal('经营记忆版本',rows.map(row=>{
        const content=JSON.parse(row.content);
        return `<details><summary>v${row.version} · ${esc(memoryState(row,content))} · ${esc(row.updated_at||'历史记录')}</summary>
          <p>${esc(content.summary||content.fact)}</p>${content.outcome?`<p>${esc(content.outcome)}</p>`:''}
          <p class="source-note">来源编号 ${esc(row.source_id)} · ${esc(content.review_note||content.verification||content.source||'')}</p></details>`;
    }).join('')+'<button class="outline" data-action="memory">返回经营记忆</button>');
}
