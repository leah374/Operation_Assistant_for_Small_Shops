'use strict';

const taskKinds = {
  wind_advice:'经营建议', wind_sources:'关注来源', fact_query: '事实查询', attribution: '涨跌归因', daily: '打烊简报', proactive: '主动提醒',
};
const taskStatuses = {active:'进行中', awaiting_input:'待补充', completed:'已完成'};
const decisionLabels = {validated_model:'百炼选择', rules:'规则选择', mandatory:'必经步骤', scope_reply:'补充周期'};
const factMetrics = {
  net_sales:'门店净销售额', paid_fen:'退款前商品实收', refund_fen:'成功退款金额',
  paid_orders:'支付订单数', units:'商品件数', ad_spend:'广告花费', ad_attributed_sales:'平台归因售券额',
  ad_roas:'平台投产比', ad_impressions:'广告曝光量', ad_clicks:'广告点击量', events:'现场经营记录',
};
function selectSalesSlice(dim, name, period, asOf, keepParent = true) {
  const filters = {[dim]:name};
  if (keepParent && dim === 'category2' && parent !== '全部') filters.category1 = parent;
  setContext({period,filters,as_of:asOf},'这段时间「'+name+'」的净销售额是多少？');
}

function selectAdUnit(dim, name = '') {
  const kind = dim === 'creative' ? '素材' : '计划';
  setContext({kind:'ads', adLabel:name ? kind+'「'+name+'」' : kind, period:'today',
    filters:{}, as_of:dash.ads.scope.as_of},'今天广告'+kind+(name ? '「'+name+'」' : '')+'的花费和表现如何？');
}

function sendContextQuestion(command) {
  if (!pendingContext) return;
  const context = pendingContext;
  const entity = Object.values(context.filters).join(' / ') || '全店';
  const text = context.kind === 'ads'
    ? command === 'fact_query' ? '今天广告'+context.adLabel+'的花费是多少？'
      : '广告'+context.adLabel+'的变化能解释门店销售额涨跌吗？'
    : command === 'fact_query' ? '这段时间「'+entity+'」的净销售额是多少？'
      : '这段时间「'+entity+'」的净销售额为什么变化？';
  return sendChat({command,text,context});
}

function messageActions(m, buttons = '') {
  const taskLink = m.payload.task_id
    ? '<button data-task-details="'+esc(m.payload.task_id)+'">任务记录</button>' : '';
  return '<div class="message-links">'+buttons+taskLink+'</div>';
}

function factQueryHtml(m) {
  const result = m.payload.result;
  const spec = result.query_spec;
  if (spec.metric === 'external_brief') return windBriefHtml(m);
  if (['wind_advice','wind_sources','wind_search'].includes(spec.metric)) return windTaskHtml(m);
  if (spec.metric === 'footfall_forecast') {
    return '<span class="message-type">到店客流预测</span><p>'+esc(m.text)+'</p>'+
      messageActions(m,result.status==='ok' ? '<button data-footfall-source="'+esc(m.id)+'">查看预测依据</button>' : '');
  }
  const scope = spec.period ? contextText(spec) : '请选择查询周期';
  const statuses = {awaiting_scope:'待确认周期', partial:'部分同步', no_data:'无匹配记录',
                    unavailable:'来源不可用', unsupported:'暂无此口径'};
  const canDiagnose = ['ok','partial'].includes(result.status) && spec.metric === 'net_sales';
  const breakdown = (result.data?.rows || []).filter(row => row.name);
  const trace = result.trace.find(row => row.tool === 'query_sales');
  const replay = trace?.result?.scope?.as_of;
  return '<span class="message-type">事实查询</span><p>'+esc(m.text)+'</p>'+
    '<p class="source-note">'+esc(scope)+(Number.isFinite(replay) ? ' · '+clock(replay) : '')+
    (statuses[result.status] ? ' · '+statuses[result.status] : '')+'</p>'+
    (result.status === 'awaiting_scope' ? '<div class="chips">'+result.options.map(key =>
      '<button data-fact-scope="'+esc(key)+'" data-msg="'+esc(m.id)+'">'+esc(state.periods[key])+'</button>').join('')+'</div>' : '')+
    (breakdown.length > 1 ? '<details><summary>查看 '+breakdown.length+' 个结果切片</summary><ul>'+
      breakdown.map(row => '<li>'+esc(row.name)+'</li>').join('')+'</ul></details>' : '')+
    messageActions(m,'<button data-fact-source="'+esc(m.id)+'">查询来源</button>'+
      (canDiagnose ? '<button data-fact-diagnosis="'+esc(m.id)+'">查涨跌原因</button>' : ''));
}

function factSourceModal(m) {
  const result = m.payload.result;
  const spec = result.query_spec;
  modal('事实查询来源','<dl class="kv-list"><dt>指标</dt><dd>'+esc(factMetrics[spec.metric])+'</dd>'+
    '<dt>范围</dt><dd>'+esc(contextText(spec))+'</dd><dt>来源引用</dt><dd>'+
    esc(result.source_refs?.join('、') || '暂无')+'</dd><dt>查询计划</dt><dd>'+
    esc(decisionLabels[result.decision.source] || result.decision.source)+'</dd></dl>'+traces(result.trace));
}

function pollKeyMetric(event) {
  const metric=event.metric||{};
  if(event.kind==='ingredient_velocity'&&Number.isFinite(metric.estimated_used))
    return [event.entity+'用量估算',metric.estimated_used.toLocaleString('zh-CN')+' '+(event.unit||''),
      Number.isFinite(metric.change_rate)?'较同期 '+pct(metric.change_rate):''];
  if(/^(product|category)_/.test(event.kind)&&Number.isFinite(metric.delta_fen))
    return [event.entity+'净销售额变化',delta(metric.delta_fen),
      Number.isFinite(metric.change_rate)?'较同期 '+(metric.change_rate>0?'+':'')+pct(metric.change_rate):''];
  if(event.kind?.startsWith('ad_plan_')&&Number.isFinite(metric.roas))
    return [event.entity+' · 平台投产比',metric.roas.toFixed(2),
      Number.isFinite(metric.cutoff_minute)?'截至 '+clock(metric.cutoff_minute):''];
  return null;
}

function pollHtml(m) {
  const p = m.result;
  if (!p) return '<p>'+esc(m.text)+'</p>';
  const rendered = p.main_agent_trace?.rendered || m.payload;
  const candidates=new Map((p.scanner?.candidates||[]).map(event=>[event.id,event]));
  const events=(m.payload.selected_event_ids||[]).map(id=>candidates.get(id)).filter(Boolean);
  const actions=[...new Set(rendered.actions||[])];
  const keyMetrics=events.map(pollKeyMetric).filter(Boolean).slice(0,2);
  if(!keyMetrics.length&&p.sales?.quality==='ok'&&Number.isFinite(p.sales.delta))
    keyMetrics.push(['净销售额变化',delta(p.sales.delta),'较历史同期']);
  const windowText = p.sales?.scope ? clock(p.sales.scope.start)+'–'+clock(p.sales.scope.end) : '';
  const hasSales = ['high','low'].includes(p.dashboard_summary?.status || p.status) ||
    events.some(event => /^(product|category)_/.test(event.kind));
  const draftButtons = events.filter(event => event.operation_offer?.mode === 'draft_only').map(event =>
    '<button data-poll-draft="'+esc(event.id)+'" data-msg="'+esc(m.id)+'" title="'+
    esc(event.operation_offer.label)+'">'+esc(event.entity)+' · 核对清单</button>').join('');
  return '<span class="alert-tag">主动提醒</span><h3>'+esc(rendered.title || m.text)+'</h3>'+
    (windowText ? '<p class="source-note">本轮销售窗口 '+esc(windowText)+'</p>' : '')+
    (actions.length?'<div class="poll-priority"><b>建议先做</b><ul>'+
      actions.slice(0,2).map(action=>'<li>'+esc(action)+'</li>').join('')+'</ul></div>':'')+
    (keyMetrics.length?'<dl class="poll-key-metrics">'+keyMetrics.map(([label,value,note])=>
      '<div><dt>'+esc(label)+'</dt><dd>'+esc(value)+'</dd>'+(note?'<small>'+esc(note)+'</small>':'')+'</div>').join('')+'</dl>':'')+
    (rendered.question ? '<p class="notice">'+esc(rendered.question)+'</p>' : '')+
    '<details><summary>查看数据与分析</summary><p>'+esc(rendered.body || '这次检查已记录。')+'</p>'+
    (actions.length>2?'<p><b>其他建议</b></p><ul>'+actions.slice(2).map(action=>'<li>'+esc(action)+'</li>').join('')+'</ul>':'')+
    '</details>'+
    '<div class="chips">'+(hasSales && p.sales?.quality === 'ok'
      ? '<button data-poll-diagnosis="'+esc(m.id)+'">查销售额原因</button>' : '')+
    (rendered.question ? '<button data-poll-fact="'+esc(m.id)+'">补充现场情况</button>' : '')+
    draftButtons+'</div>'+
    messageActions(m,'<button data-poll-trace="'+esc(p.id)+'">查看触达记录</button>');
}

function checklistHtml(m) {
  const {title, actions, run_id} = m.payload;
  return '<span class="message-type">待核对清单</span><h3>'+esc(title)+'</h3><ul>'+
    actions.map(action => '<li>'+esc(action)+'</li>').join('')+'</ul>'+
    messageActions(m,'<button data-poll-trace="'+esc(run_id)+'">查看来源提醒</button>');
}

async function openProactiveSettings() {
  const [config,runs]=await Promise.all([api('/api/proactive/settings'),api('/api/proactive/runs')]);
  const next=config.next_due_at&&config.enabled?boardTime(config.next_due_at*1000):null;
  modal('主动提醒',`<p class="subtle">后台扫描生成候选，主 Agent 决定哪些变化值得提醒。</p>
    <form id="proactive-settings-form" class="form-grid proactive-settings-form">
      <label>提醒状态<select name="enabled">${options({on:'已开启',off:'已关闭'},config.enabled?'on':'off')}</select></label>
      <label>后台扫描间隔（分钟）<input required type="number" name="interval" min="1" max="240" step="1"
        value="${esc(config.interval_minutes)}"></label>
      <div><button class="primary" type="submit">保存提醒设置</button></div>
    </form>
    ${next?`<p class="source-note">下一次后台扫描约在 ${esc(next)}</p>`:''}
    <h3>最近扫描</h3>
    ${runs.length?`<ul class="proactive-scan-list">${runs.slice(0,8).map(run=>`<li>
      <span>${esc(run.created_at.slice(5,16).replace('T',' '))} · 候选 ${run.candidate_count} 条 · ${run.delivered?'已提醒':'未发送'}</span>
      <button type="button" class="quiet" data-poll-trace="${esc(run.id)}">查看记录 ↗</button></li>`).join('')}</ul>`:
      '<p class="muted">当前情境还没有后台扫描记录。</p>'}`);
}

async function pollTraceModal(id) {
  const result = await api('/api/proactive/run?id='+encodeURIComponent(id));
  const remoteTraces = await api('/api/langfuse/traces?run_id='+encodeURIComponent(id));
  const scan = result.scanner || {};
  const main = result.main_agent_trace || {};
  const selected = new Set(main.selected_event_ids || []);
  const candidates = (scan.candidates || []).map(event => {
    const rejected = (main.rejected || []).find(row => row.event_id === event.id);
    return '<details><summary>'+esc(event.headline)+' · '+(selected.has(event.id) ? '已选入' : '未选入')+
      '</summary><p>'+esc(rejected?.reason || event.action)+'</p><pre>'+
      esc(JSON.stringify({metric:event.metric,source_ids:event.source_ids},null,2))+'</pre></details>';
  }).join('');
  modal('本轮扫描与主动触达','<p class="source-note">'+esc(result.created_at.slice(0,16).replace('T',' '))+'</p>'+
    '<h3>扫描候选 · '+(scan.candidates?.length || 0)+' 条</h3>'+
    (candidates || '<p>本轮无需推送候选。</p>')+
    '<h3>触达结果</h3><p>'+esc(main.delivered ? '已发送到对话' : '本轮未发送')+
    (main.selection_source ? ' · '+esc(decisionLabels[main.selection_source]) : '')+'</p>'+
    (main.rendered ? '<p>'+esc(main.rendered.body)+'</p>' : '<p>'+esc(main.rejected?.at(-1)?.reason || '')+'</p>')+
    '<details><summary>扫描门控与筛选记录</summary><pre>'+
    esc(JSON.stringify({checks:scan.checks,rejected:main.rejected,model:main.model},null,2))+'</pre></details>'+traceLinks(remoteTraces));
}

function traceLinks(rows) {
  return '<details open><summary>Langfuse trace · '+rows.length+' 次</summary>'+
    (rows.length ? rows.map(row => '<p class="source-note">'+esc(row.created_at.slice(0,16).replace('T',' '))+
      ' · '+esc(row.kind)+' · '+(row.url ? '<a href="'+esc(row.url)+'" target="_blank" rel="noopener noreferrer">打开 Langfuse trace ↗</a>' :
      esc(row.last_error || (row.status==='pending' ? '待投递；完成项目配置后自动重试' : row.status)))+'</p>').join('') :
      '<p class="source-note">这条记录尚未生成远程 trace。</p>')+'</details>';
}

function taskHeader() {
  const task = conversation?.active_task;
  const el = $('#task-status');
  el.textContent = task ? (taskKinds[task.kind] || '经营任务')+' · '+(taskStatuses[task.status] || '进行中') : '当前暂无任务';
  el.title = task?.subject || '';
}

async function tasksModal() {
  const tasks = (await api('/api/tasks'+chatQuery())).filter(task => task.conversation_id === conversationId);
  modal('当前对话的任务',tasks.length ? tasks.map(task =>
    '<button class="thread-button" data-task-details="'+esc(task.id)+'">'+esc(task.subject)+
    '<small>'+esc(taskKinds[task.kind] || '经营任务')+' · '+esc(taskStatuses[task.status] || task.status)+
    (task.id === conversation.active_task?.id ? ' · 当前' : '')+'</small></button>').join('') :
    '<p>问一个经营问题，或打开简报与主动提醒，即可在这里查看任务。</p>');
}

async function taskModal(id) {
  const [{task, events, messages}, remoteTraces] = await Promise.all([
    api('/api/task?id='+encodeURIComponent(id)+chatQuery('&')),
    api('/api/langfuse/traces?task_id='+encodeURIComponent(id))]);
  const ranges = JSON.parse(task.filters || '{}');
  const type = taskKinds[task.kind] || '经营任务';
  const latest = messages.filter(message => message.role === 'assistant').at(-1);
  const eventLabels = {created:'创建任务', updated:'更新状态', diagnosis_revision:'保存诊断版本',
    fact_result:'保存查询结果', clarified:'保存简报补充', resumed:'继续任务', draft_created:'生成核对清单',
    owner_fact:'记录现场事实'};
  modal(type+' · 任务记录','<h3>'+esc(task.subject)+'</h3><p class="source-note">'+
    esc(contextText({period:task.period,filters:ranges}))+' · '+esc(taskStatuses[task.status] || task.status)+'</p>'+
    (task.source_id?.startsWith('task_') ?
      '<div class="message-links"><button data-task-details="'+esc(task.source_id)+'">查看来源任务</button></div>' : '')+
    '<div class="chips">'+(latest ? '<button data-jump-message="'+esc(latest.id)+'">定位到回答</button>' : '')+
    (['fact_query','attribution'].includes(task.kind) && (task.kind === 'attribution' || task.status==='awaiting_input')
      ? '<button data-resume-task="'+esc(id)+'">继续这个任务</button>' : '')+
    '</div><details><summary>版本与路由</summary><ol>'+events.map(event => '<li>'+
      esc(eventLabels[event.kind] || event.kind)+(event.payload.version ? ' v'+event.payload.version : '')+
      (event.payload.routing?.decision_source ? ' · '+esc(decisionLabels[event.payload.routing.decision_source]) : '')+
      '</li>').join('')+'</ol></details>'+traceLinks(remoteTraces));
}

function jumpToMessage(id) {
  const index = conversation.messages.findIndex(message => message.id === id);
  if (index < 0) return;
  messageLimit = Math.max(messageLimit,conversation.messages.length-index);
  renderChat();
  showAssistant();
  const target = document.getElementById(id);
  if (target) {
    target.scrollIntoView({block:'nearest'});
    target.classList.add('message-highlight');
  }
}
