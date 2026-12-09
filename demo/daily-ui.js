'use strict';
window.renderClosingReport=function(m){
  const r=m.result,part=r.selected,answer=r.owner_answer;
  const latest=!(conversation?.messages || []).some(message=>message.kind==='daily' && message.result?.family_id===r.family_id && message.result.version>r.version);
  const links=r.evidence_links.map(e=>`<a href="${esc(e.url.replace(/^\//, ''))}" target="_blank" rel="noopener">${esc(e.label)}</a>`).join(' · ');
  return `<h3>${esc(r.business_date)} 打烊简报 · v${r.version}</h3><p class="source-note">${r.status==='provisional'?'暂报 · ':''}截至 ${esc(r.context.as_of.slice(11,16))} · 模拟经营数据 · ${r.model.status==='ok'?'百炼模型已整理':'规则整理（模型 '+esc(r.model.status)+'）'}</p>
  <h4>整体销售额</h4>${part.overall.map(f=>`<p>${esc(f.text)}</p>`).join('')}
  <h4>核心贡献维度</h4>${part.contributions.map(f=>`<p>${esc(f.text)}</p>`).join('')||'<p>未发现达到阈值的核心切片，或当前数据不足。</p>'}<small>跨维度贡献不可累加；金额定位不等于因果证明。</small>
  <h4>明日事件、销售额预测和建议</h4>${part.tomorrow.map(f=>`<p>${esc(f.text)}</p>`).join('')}<ul>${part.actions.map(f=>`<li>${esc(f.text)}</li>`).join('')}</ul>
  ${r.store_goals?.some(item=>item.kind==='goal')?`<p class="source-note">经营目标 · ${r.store_goals.filter(item=>item.kind==='goal').map(item=>esc(item.title)).join('、')}</p>`:''}
  ${r.store_followups?.length?`<h4>待跟进</h4><ul>${r.store_followups.map(item=>`<li>${esc(item.title)} · ${esc(item.due_day)} ${clock(item.due_minute)}${item.verify_metric?' · '+esc(item.verify_metric):''}</li>`).join('')}</ul>`:''}
  <h4>需要你确认的事</h4>${answer?`<p>已记录：${esc(answer.answer)} ${esc(answer.note)}。</p>`:!latest?'<p class="source-note">已在后续版本处理。</p>':`<p>${esc(r.question)}</p><div class="chips">${r.options.map(a=>`<button data-daily-clarify="${esc(a)}" data-report-id="${r.id}" data-version="${r.version}">${esc(a)}</button>`).join('')}</div>`}
  <div class="message-links"><a href="daily-data.html?report_id=${r.id}" target="_blank" rel="noopener">打开本次原数据看板</a><button data-evidence="${esc(m.id)}">查看工作流与工具</button>${r.sales?.quality==='ok'?`<button data-report-diagnosis="${esc(m.id)}">查这份简报的涨跌原因</button>`:''}${m.payload.task_id?`<button data-task-details="${esc(m.payload.task_id)}">任务记录</button>`:''}</div><details><summary>数据来源与快照</summary><p>${links}</p></details>`;
};
window.openDailySchedule=async function(){
  const [s,model]=await Promise.all([api('/api/daily/schedule'),api('/api/daily/model')]);
  modal('打烊简报触发设置',`<form id="daily-schedule-form"><label><input type="checkbox" name="enabled" ${s.enabled?'checked':''}> 每天生成并推送简报</label><div class="form-grid"><label>触发时间（北京时间）<input type="time" name="trigger_time" required value="${esc(s.trigger_time)}"></label><label>触发时钟<select name="clock_mode"><option value="replay" ${s.clock_mode==='replay'?'selected':''}>演示回放时间</option><option value="wall" ${s.clock_mode==='wall'?'selected':''}>电脑实际北京时间</option></select></label></div><label><input type="checkbox" name="model_enabled" ${s.model_enabled?'checked':''}> 使用百炼模型整理简报</label><p class="source-note">${esc(model.model)} · ${model.configured?'后端已配置API Key':'后端尚未配置API Key'}。每天每种演示情境只自动推送一次；电脑时钟模式仍使用固定模拟营业日的数据。设置到当前时间之前会在下次检查时补发。服务关闭期间不运行。</p><button type="submit" class="primary">保存设置</button></form>`);
};
document.addEventListener('click',e=>{
  const b=e.target.closest('[data-daily-clarify]');if(!b)return;
  modal('补充明日安排',`<form id="daily-clarify-form" data-report-id="${esc(b.dataset.reportId)}" data-version="${esc(b.dataset.version)}"><input type="hidden" name="answer" value="${esc(b.dataset.dailyClarify)}"><p>你的回答：${esc(b.dataset.dailyClarify)}</p><label>具体情况<textarea name="note" maxlength="1000" placeholder="例如预计到货时间、受影响商品；不确定可留空"></textarea></label><button type="submit" class="primary">确认并更新简报</button></form>`);
});
document.addEventListener('submit',async e=>{
  const f=e.target;if(!['daily-schedule-form','daily-clarify-form'].includes(f.id))return;
  e.preventDefault();const b=f.querySelector('[type="submit"]');b.disabled=true;
  try{
    const d=Object.fromEntries(new FormData(f));
    if(f.id==='daily-schedule-form'){
      await api('/api/daily/schedule',{...d,enabled:f.elements.enabled.checked,model_enabled:f.elements.model_enabled.checked});
      $('#modal').close();toast('打烊简报触发设置已保存');
    }else{
      await sendChat({command:'daily_reply',text:d.answer+' '+d.note,report_id:f.dataset.reportId,expected_version:Number(f.dataset.version),...d});
      $('#modal').close();
    }
  }catch(error){toast(error.message)}finally{b.disabled=false}
});
