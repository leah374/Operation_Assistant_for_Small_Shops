'use strict';

const boardRefreshPresets = {0:'关闭自动刷新',30:'每 30 秒',60:'每 1 分钟',300:'每 5 分钟',
  900:'每 15 分钟',1800:'每 30 分钟'};
let boardRefreshSeconds=30;
try{
  const saved=localStorage.getItem('tea.boardRefreshSeconds');
  if(saved!==null&&Object.hasOwn(boardRefreshPresets,saved))boardRefreshSeconds=Number(saved);
}catch{}

function setBoardRefresh(seconds) {
  if(!Object.hasOwn(boardRefreshPresets,seconds))return;
  boardRefreshSeconds=seconds;
  try{localStorage.setItem('tea.boardRefreshSeconds',String(seconds))}catch{}
}

function boardRefreshControls() {
  return `<div class="board-refresh-controls">
    <label for="board-refresh-interval">自动刷新</label>
    <select id="board-refresh-interval">${options(boardRefreshPresets,String(boardRefreshSeconds))}</select>
    <button class="primary" data-action="refresh-board">刷新数据</button>
  </div>`;
}

function boardTime(value) {
  return new Date(value).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit'});
}

function liveConclusion(summary) {
  const status=summary.status;
  const actionable=['attention','high','low'].includes(status);
  const primary=summary.focus==='ads'
    ? `<button data-ad-plan="${esc(summary.entity)}" class="conclusion-link">核查投流 ↗</button>`
    : summary.focus==='service'
      ? '<button data-action="ask-service" class="conclusion-link">核查履约 ↗</button>'
      : '<button data-action="ask-board-change" class="conclusion-link">查涨跌原因 ↗</button>';
  return `<section class="card summary ${esc(status)}" aria-labelledby="conclusion-title">
    <div class="card-head"><div class="conclusion-label"><i></i><h3>当前经营概览</h3></div>
    <span class="data-badge">观察窗 ${clock(summary.scope.start)}–${clock(summary.scope.end)}</span></div>
    <div class="conclusion-content"><div><h2 id="conclusion-title">${esc(summary.title)}</h2>
    ${summary.detail?`<p>${esc(summary.detail)}</p>`:''}
    ${summary.action?`<p class="next-action">${esc(summary.action)}</p>`:''}</div>
    ${actionable?`<div class="conclusion-links">${primary}</div>`:''}
    </div>
  </section>`;
}

function metric(label, value, note) {
  return `<div class="overview-metric"><span>${esc(label)}</span><b>${value}</b><small>${esc(note)}</small></div>`;
}

function overview(sales, ads, ops) {
  const totals = ads.groups.plan.reduce((s, row) => ({
    spend: s.spend + row.spend, revenue: s.revenue + row.actual,
    baselineRevenue: s.baselineRevenue + row.baseline, baselineSpend: s.baselineSpend + row.baseline_spend,
    clicks: s.clicks + row.clicks, impressions: s.impressions + row.impressions,
    conversions: s.conversions + row.conversions
  }), {spend: 0, revenue: 0, baselineRevenue: 0, baselineSpend: 0, clicks: 0, impressions: 0, conversions: 0});
  const roas = totals.spend ? (totals.revenue / totals.spend).toFixed(2) : '—';
  const change = sales.quality === 'ok' && sales.pct !== null
    ? `<strong class="${sales.delta < 0 ? 'negative' : 'positive'}">${sales.delta > 0 ? '+' : ''}${pct(sales.pct)}</strong>` : '';
  return `<div class="overview-grid">
    <section class="overview-card"><a href="#sales-detail" class="overview-title"><span>门店交易</span><span aria-hidden="true">↗</span></a>
      ${metric('净销售额', cash(sales.actual) + change, sales.quality === 'ok' ? '较可比 ' + delta(sales.delta) : '交易或基线待齐全')}
      <div class="overview-secondary">
        ${metric('支付订单', sales.orders + ' <em>单</em>', '已确认成交')}
        ${metric('每单净额', sales.orders ? cash(sales.aov) : '—', '净销售额 ÷ 支付订单')}
      </div>
    </section>
    <section class="overview-card"><a href="#ads" class="overview-title"><span>投流表现</span><span aria-hidden="true">↗</span></a>
      ${metric('平台归因售券额', ads.groups.plan.length ? cash(totals.revenue) : '—', '完整小时 · 截至 ' + clock(ads.cutoff))}
      <div class="overview-secondary">
        ${metric('投放消耗', ads.groups.plan.length ? cash(totals.spend) : '—', '模拟广告报表')}
        ${metric('平台投产比', roas, '点击率 ' + pct(totals.impressions ? totals.clicks / totals.impressions : null))}
      </div>
    </section>
    <section class="overview-card"><a href="#service" class="overview-title"><span>体验与履约</span><span aria-hidden="true">↗</span></a>
      ${metric('90% 样本出杯不超过', ops.p90 === null ? '—' : ops.p90 + ' <em>分钟</em>', '已出杯样本 ' + ops.observed + '/' + ops.orders + ' 单')}
      <div class="overview-secondary">
        ${metric('成功退款', cash(sales.refund), '跟随交易范围')}
        ${metric('待关注反馈', ops.care_count + ' <em>条</em>', '今日可见反馈 ' + ops.feedback_count + ' 条')}
      </div>
    </section>
  </div>`;
}

function serviceCard(ops) {
  const tone = {positive: '正向反馈', negative: '待关注', neutral: '顾客反馈'};
  const rows = ops.feedback.map(item => `<li class="feedback-row">
    <span class="feedback-tone ${esc(item.tone)}">${tone[item.tone]}</span>
    <b>“${esc(item.text)}”</b><small>${esc(item.channel)} · ${clock(item.minute)}</small></li>`);
  return `<section class="card service-card" id="service"><div class="card-head">
    <div><h2>体验与履约</h2><p class="sub">门店服务记录 · 今日截至 ${clock(ops.as_of)}</p></div>
    <button class="quiet" data-action="ask-service">请助手核查</button></div>
    <div class="service-strip">
      <div><span>出杯样本覆盖</span><b>${pct(ops.orders ? ops.observed / ops.orders : null)}</b></div>
      <div><span>出杯耗时 ≥15 分钟</span><b>${ops.slow} <small>单</small></b></div>
      <div><span>正向与待关注反馈</span><b>${ops.feedback_count} <small>条可见记录</small></b></div>
    </div>
    <h3>最近顾客反馈</h3>
    ${rows.length ? '<ul class="feedback-list">' + rows.join('') + '</ul>' : '<p class="muted feedback-empty">当前时点还没有可见反馈。</p>'}
    <p class="source-note">模拟顾客反馈与已出杯订单样本，覆盖率以可见支付订单计。</p>
  </section>`;
}

function footfallWindow([start, end]) {
  return clock(start) + '–' + clock(end);
}

function footfallCard(forecast) {
  const heading = '<h2 id="footfall-title">预计到店客流</h2>';
  if (forecast.status !== 'ok') {
    return `<section class="card footfall-card" aria-labelledby="footfall-title">${heading}
      <p class="sub">${esc(forecast.message)}</p></section>`;
  }
  const {expected, history_range: range, sample_days: days, window: timeWindow, segments, peak, hints} = forecast;
  const scale = Math.max(1,...segments.map(item=>item.expected));
  const bars = segments.map(item => {
    const busiest = item.start === peak.start;
    const time = footfallWindow([item.start,item.end]);
    return `<li class="${busiest?'peak':''}" title="${time} · 预计 ${item.expected} 人次">
      <span class="footfall-count">${item.expected}<span class="sr-only"> 人次</span></span>
      <span class="footfall-track" aria-hidden="true"><i style="--fill:${item.expected/scale*100}%"></i></span>
      <span>${time}</span></li>`;
  }).join('');
  const method = forecast.adjustment_pct
    ? '已按近期客流' + (forecast.adjustment_pct > 0 ? '上调 ' : '下调 ') + Math.abs(forecast.adjustment_pct) + '%'
    : '采用历史同期';
  return `<section class="card footfall-card" aria-labelledby="footfall-title">
    <div class="card-head">
      <div>${heading}<p class="sub">${footfallWindow(timeWindow)} · ${esc(forecast.source)}</p></div>
      <button class="quiet" data-action="ask-footfall">问助手怎么准备 ↗</button>
    </div>
    <div class="footfall-main">
      <div class="footfall-total"><b>${expected}</b><span>人次</span>
        <small>历史参考 ${range.join('–')} 人次 · ${days.length} 个同星期样本</small></div>
      <ol class="footfall-slots" aria-label="各时段预计到店人次">${bars}</ol>
    </div>
    <div class="footfall-foot"><p>
      <b>${footfallWindow([peak.start,peak.end])} 较集中</b> · ${esc(method)}
      ${hints.length ? `<span class="footfall-hint">${esc(hints[0].text)}</span>` : ''}
    </p><button class="conclusion-link" data-action="footfall-evidence">查看依据</button></div>
  </section>`;
}

function footfallEvidence(forecast) {
  const validation = forecast.validation;
  const recent = forecast.recent;
  const notes = forecast.hints.map(item=>`<li>${esc(item.text)} · ${esc(item.source)}</li>`);
  modal('到店客流预测依据', `<dl class="kv-list">
    <dt>口径</dt><dd>${esc(forecast.definition)} · ${esc(forecast.source)}</dd>
    <dt>预测窗口</dt><dd>${footfallWindow(forecast.window)}</dd>
    <dt>历史样本</dt><dd>${forecast.sample_days.map(esc).join('、')}</dd>
    <dt>历史范围</dt><dd>${forecast.history_range.join('–')} 人次，同期样本的最小至最大值</dd>
    <dt>近期观测</dt><dd>${recent ? footfallWindow(recent.window)+' 实测 '+recent.observed+' 人次' : '当前缺少完整一小时进店记录'}</dd>
    <dt>滚动回测</dt><dd>${validation.samples ? `在 ${validation.samples} 个历史同星期样本上，基准平均误差
      ${validation.baseline_mae} 人次，近期修正平均误差 ${validation.adjusted_mae} 人次。` : '当前窗口可用回测样本不足。'}
      ${forecast.adjustment_pct ? '本次已采用近期修正。' : '本次采用历史同期基准。'}</dd>
    </dl>${notes.length ? '<h3>已知提醒</h3><ul>'+notes.join('')+'</ul><p class="source-note">天气和活动仅用于提示。</p>' : ''}
    <p class="source-note">回测使用模拟计数，误差用于演示方法选择。末尾不足 15 分钟的时段按时长估算。</p>`);
}

function boardHtml(data) {
  const sales = data.sales;
  return `<div class="board-head">
    <div><h2>实时经营看板</h2><p class="sub">${esc(state.day)} · ${clock(state.minute)} 回放 · 模拟数据</p></div>
    ${boardRefreshControls()}
    <p class="board-freshness"><span>销售数据截至 ${clock(data.snapshot.sales_watermark)}</span>
      <span>看板更新于 ${esc(boardTime(data.snapshot.generated_at))}</span></p>
  </div>
  ${liveConclusion(data.live_summary)}
  ${data.footfall ? footfallCard(data.footfall) : ''}
  ${overview(sales, data.ads, data.experience)}
  <nav class="board-nav" aria-label="看板分区">
    ${data.merchandising?'<a href="#launch-performance">新品</a><a href="#offer-performance">优惠活动</a>':''}
    <a href="#sales-detail">交易与销售</a><a href="#ads">投流明细</a><a href="#service">体验与履约</a><a href="#store-events">现场情况</a>
  </nav>
  ${data.merchandising?`<div class="merchandising-grid">
    ${launchBoard(data.merchandising.launches)}${offerBoard(data.merchandising.promotions)}</div>`:''}
  <section class="card" id="sales-detail"><div class="card-head">
    <div><h2>销售趋势</h2><p class="sub">净销售额 · 商品实收减成功退款</p></div>
    <div class="tabs period-tabs"><button data-period="today" class="${period==='today'?'active':''}">今日累计</button>
    <button data-period="hour" class="${period==='hour'?'active':''}">近一小时</button></div></div>
    ${sales.quality==='ok'? '<div class="chart-legend"><span>本期</span><span>可比</span></div>'+chart(sales.dimensions.hour):'<div class="notice">数据暂未齐全，销售走势比较暂停。</div>'}
    <div class="card-foot"><span>可比基线 ${esc(sales.baseline_dates.join('、') || '待齐全')}</span>
      <button class="quiet" data-action="baseline">口径与样本</button>
      <button class="quiet" data-action="dashboard-context">带入助手</button></div>
  </section>
  <section class="card" id="dimensions"><div class="card-head">
    <div><h2>销售额贡献拆解</h2><p class="sub">变化金额 ÷ 全店变化金额</p></div>
    <label class="sr-only" for="dimension">贡献维度</label><select id="dimension">${options(state.dimensions,dimension)}</select></div>
    ${parent!=='全部' ? `<p class="muted">${esc(parent)} <button data-action="all-categories" class="quiet">返回全部</button></p>` : ''}
    <div id="dimension-table"></div>
    <p class="source-note">一级品类可展开二级品类。跨维度不可累加，负贡献为抵消项。</p>
  </section>
  <section class="card" id="ads"><div class="card-head">
    <div><h2>投流计划与素材</h2><p class="sub">今日完整小时 · 截至 ${clock(data.ads.cutoff)}</p></div>
    <button data-action="ask-ads" class="quiet">与助手核查</button></div>
    <div class="tabs"><button data-ad="plan" class="${adDimension==='plan'?'active':''}">计划</button>
    <button data-ad="creative" class="${adDimension==='creative'?'active':''}">素材</button></div>
    <div id="ad-table"></div><p class="source-note">贡献度分母为广告归因售券额总变化，和门店销售额分开统计。</p>
  </section>
  ${serviceCard(data.experience)}
  <section class="card" id="store-events"><div class="card-head"><h2>现场情况</h2>
    <button data-action="fact" class="quiet">补充现场</button></div>${eventsHtml(data.events.rows)}</section>`;
}
