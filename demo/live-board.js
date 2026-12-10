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
  const actions={
    ads: `<button data-ad-plan="${esc(summary.entity)}" class="conclusion-link">核查投流 ↗</button>`,
    service: '<button data-action="ask-service" class="conclusion-link">核查履约 ↗</button>',
    onsite: '<a href="#store-events" class="conclusion-link">看现场记录 ↘</a>'
  };
  const primary=actions[summary.focus] ??
    '<button data-action="ask-board-change" class="conclusion-link">查涨跌原因 ↗</button>';
  return `<section class="card summary ${esc(status)}" aria-labelledby="conclusion-title">
    <div class="card-head"><div class="conclusion-label"><i></i><h3>现在关注</h3></div>
    <span class="data-badge">${summary.focus==='onsite'?'截至 '+clock(summary.scope.as_of):
      clock(summary.scope.start)+'–'+clock(summary.scope.end)}</span></div>
    <div class="conclusion-content"><div><h2 id="conclusion-title">${esc(summary.title)}</h2>
    ${summary.detail?`<p>${esc(summary.detail)}</p>`:''}
    ${summary.action?`<p class="next-action">${esc(summary.action)}</p>`:''}</div>
    ${actionable?`<div class="conclusion-links">${primary}</div>`:''}
    </div>
  </section>`;
}

function metric(label, value, note) {
  return `<div class="overview-metric"><span>${esc(label)}</span><b>${value}</b>${note ? '<small>'+esc(note)+'</small>' : ''}</div>`;
}

function overview(pulse, ops) {
  const {today, hour, recent_service: recent} = pulse;
  const duration = hour.scope.end-hour.scope.start;
  const missingWindow = hour.watermark<hour.scope.end && hour.watermark<=hour.scope.start;
  const window = clock(hour.scope.start) + '–' + clock(Math.max(hour.scope.start, Math.min(hour.scope.end,hour.watermark)));
  const hot = !missingWindow && hour.top_drink;
  return `<div class="overview-grid">
    <section class="overview-card"><button class="overview-title" data-trade-window="today" data-trade-section="sales-detail"><span>今日营业</span><span aria-hidden="true">↗</span></button>
      ${metric('净销售额', cash(today.actual), '截至 ' + clock(Math.min(today.watermark, hour.scope.end)))}
      <div class="overview-secondary">
        ${metric('已成交', today.orders + ' <em>单</em>')}
        ${metric('每单净额', today.orders ? cash(today.aov) : '—')}
      </div>
    </section>
    <section class="overview-card"><button class="overview-title" data-trade-window="hour" data-trade-section="dimensions"><span>${duration>=60?'近一小时来单':'开店以来的成交'}</span><span aria-hidden="true">↗</span></button>
      ${metric('已成交', missingWindow ? '—' : hour.orders + ' <em>单</em>',
        missingWindow ? '该时段数据待同步' : window + (hour.watermark<hour.scope.end ? ' · 部分待同步' : ''))}
      <div class="overview-secondary">
        ${metric('净销售额', missingWindow ? '—' : cash(hour.actual))}
        ${metric('售出饮品', missingWindow ? '—' : hour.drink_units + ' <em>杯</em>')}
      </div>
      ${hot ? `<button class="hot-drink" data-context-dim="product" data-name="${esc(hot.name)}">
        <span>热卖</span> <b>${esc(hot.name)}</b> ${hot.units} 杯</button>` : ''}
    </section>
    <section class="overview-card"><a href="#service" class="overview-title"><span>出杯与反馈</span><span aria-hidden="true">↗</span></a>
      ${metric('今日出杯时长', ops.p90 === null ? '—' : ops.p90 + ' <em>分钟</em>',
        ops.p90 === null ? '暂无已出杯样本' : '九成已出杯样本在此时长内')}
      <div class="overview-secondary">
        ${metric('等待 ≥15 分钟', recent.observed ? recent.slow + ' <em>单</em>' : '—',
          recent.observed ? '已出杯记录 ' + recent.observed + ' 单' : '暂无已出杯样本')}
        ${metric('今日负向反馈', ops.feedback_count ? ops.care_count + ' <em>条</em>' : '—', '可见反馈记录')}
      </div>
    </section>
  </div>`;
}

function adOverview(ads) {
  const plans = ads.groups.plan;
  if (!plans.length) return '';
  const spend = plans.reduce((sum, plan) => sum+plan.spend,0);
  const revenue = plans.reduce((sum, plan) => sum+plan.actual,0);
  return `<div class="service-strip">
    <div><span>已花费</span><b>${cash(spend)}</b></div>
    <div><span>广告归因售券额</span><b>${cash(revenue)}</b></div>
    <div><span>平台投产比</span><b>${spend ? (revenue/spend).toFixed(2) : '—'}</b></div>
  </div>`;
}

function serviceCard(ops, refund) {
  const tone = {positive: '正向反馈', negative: '待关注', neutral: '顾客反馈'};
  const rows = ops.feedback.map(item => `<li class="feedback-row">
    <span class="feedback-tone ${esc(item.tone)}">${tone[item.tone]}</span>
    <b>“${esc(item.text)}”</b><small>${esc(item.channel)} · ${clock(item.minute)}</small></li>`);
  return `<section class="card service-card" id="service"><div class="card-head">
    <div><h2>体验与履约</h2><p class="sub">门店服务记录 · 今日截至 ${clock(ops.as_of)}</p></div>
    <button class="quiet" data-action="ask-service">请助手核查</button></div>
    <div class="service-strip">
      <div><span>出杯样本覆盖</span><b>${pct(ops.orders ? ops.observed / ops.orders : null)}</b></div>
      <div><span>出杯耗时 ≥15 分钟</span><b>${ops.observed ? ops.slow+' <small>单</small>' : '—'}</b></div>
      <div><span>今日成交单已退款</span><b>${cash(refund)}</b></div>
    </div>
    <h3>最近顾客反馈</h3>
    ${rows.length ? '<ul class="feedback-list">' + rows.join('') + '</ul>' : '<p class="muted feedback-empty">当前时点还没有可见反馈。</p>'}
    <p class="source-note">出杯时长来自模拟的已出杯订单。店内排队、未出杯积单和待处理退款暂无数据。</p>
  </section>`;
}

function footfallWindow([start, end]) {
  return clock(start) + '–' + clock(end);
}

function footfallCard(forecast) {
  const heading = '<h2 id="footfall-title">预计到店客流</h2>';
  if (forecast.status !== 'ok') {
    return `<section class="card footfall-card" id="footfall" aria-labelledby="footfall-title">${heading}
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
  return `<section class="card footfall-card" id="footfall" aria-labelledby="footfall-title">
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

function salesTrendRows(trend) {
  const byHour=new Map(trend.hours.map(row=>[parseInt(row.name,10),row]));
  const rows=[];
  const end=Math.min(trend.scope.end,trend.watermark);
  for(let start=trend.scope.start;start<end;start+=60){
    const row=byHour.get(Math.floor(start/60));
    rows.push({start,end:Math.min(start+60,end),actual:row?.actual??0,baseline:row?.baseline??0});
  }
  return rows;
}

function trendAxis(values, traffic) {
  const unitSize=traffic?1:100;
  const highest=Math.max(1,...values)/unitSize;
  const target=Math.max(1,highest/4);
  const magnitude=10**Math.floor(Math.log10(target));
  const step=[1,2,2.5,5,10].map(factor=>factor*magnitude)
    .find(value=>value>=target&&(!traffic||Number.isInteger(value)));
  const intervals=Math.max(1,Math.ceil(highest/step));
  const ticks=Array.from({length:intervals+1},(_,index)=>({
    pos:index/intervals*100,value:(intervals-index)*step,
  }));
  return {ticks, maximum:intervals*step*unitSize, unit:traffic?'人次':'元'};
}

function trendChart(trends, window, compare) {
  const traffic=window==='hour';
  const rows=traffic?trends.footfall.segments:salesTrendRows(trends.sales);
  const canCompare=traffic?rows.some(row=>row.baseline!==null):trends.sales.quality==='ok';
  const withBaseline=compare&&canCompare;
  if(!rows.length)return `<p class="muted">${traffic?'当前没有已结束的 5 分钟营业时段。':'当前没有可显示的营业时段。'}</p>`;
  const fmt=traffic?value=>value+' 人次':cash;
  const values=rows.flatMap(row=>withBaseline?[row.actual,row.baseline]:[row.actual]).filter(value=>value!==null);
  const axis=trendAxis(values,traffic);
  const bar=(value,isBaseline=false)=>{
    const css=isBaseline?'base':'actual';
    if(value===null)return `<i class="${css} chart-missing"></i>`;
    return `<i class="${css}${value===0?' chart-zero':''}" style="height:${Math.max(0,value)/axis.maximum*100}%"></i>`;
  };
  const bars=rows.map(row=>{
    const label=footfallWindow([row.start,row.end])+' · '+(row.actual===null?'实际待同步':'实际 '+fmt(row.actual))+
      (withBaseline?' / 历史同期 '+(row.baseline===null?'暂无':fmt(row.baseline)):'');
    return `<div class="chart-col" title="${esc(label)}"><div class="chart-bars" role="img" aria-label="${esc(label)}">
      ${bar(row.actual)}${withBaseline?bar(row.baseline,true):''}</div><span class="chart-time">${clock(row.start)}</span></div>`;
  }).join('');
  const pending=traffic&&rows.some(row=>row.actual===null);
  return `<div class="trend-caption"><span class="trend-unit">${axis.unit}</span><div class="chart-legend"><span class="actual">实际</span>
    ${withBaseline?'<span class="base">历史同期</span>':''}${pending?'<span class="missing">待同步</span>':''}</div></div>
    <div class="trend-frame">
      <div class="trend-axis" aria-label="${axis.unit}刻度">${axis.ticks.map(tick=>
        `<span style="--tick:${tick.pos}%">${tick.value.toLocaleString('zh-CN')}</span>`).join('')}</div>
      <div class="trend-plot">
        <div class="trend-grid" aria-hidden="true">${axis.ticks.map(tick=>
          `<i style="--tick:${tick.pos}%"></i>`).join('')}</div>
        <div class="chart${traffic?' traffic-chart':''}">${bars}</div>
      </div>
    </div>`;
}

function trendCard(trends) {
  const traffic=period==='hour';
  const canCompare=traffic?trends.footfall.segments.some(row=>row.baseline!==null):trends.sales.quality==='ok';
  const subtitle=traffic?['进店人次','每 5 分钟',trends.footfall.window&&footfallWindow(trends.footfall.window),
    trends.footfall.source].filter(Boolean).join(' · '):'净销售额 · 每小时 · 商品实收减成功退款';
  return `<section class="card" id="sales-detail"><div class="card-head">
    <div><h2>分时营业走势</h2><p class="sub">${esc(subtitle)}</p></div>
    <div class="tabs period-tabs"><button type="button" data-period="today" class="${!traffic?'active':''}" aria-pressed="${!traffic}">今日分时</button>
    <button type="button" data-period="hour" class="${traffic?'active':''}" aria-pressed="${traffic}">近一小时客流</button></div></div>
    ${!traffic&&trends.sales.quality==='delayed'?'<p class="notice">部分交易待同步，图表仅展示已入账记录。</p>':''}
    <div id="board-sales-chart">${trendChart(trends,period,showSalesComparison)}</div>
    <div class="card-foot">
      <label class="chart-toggle"><input id="board-compare" type="checkbox" ${showSalesComparison&&canCompare?'checked':''} ${canCompare?'':'disabled'}> 对照历史同期</label>
      <button class="quiet" data-action="baseline">统计口径</button>
      <button class="quiet" data-action="diagnose-sales-window">${traffic?'查同期销售额涨跌':'查涨跌原因'} ↗</button></div>
  </section>`;
}

function boardHtml(data) {
  return `<div class="board-head">
    <div><h2>实时经营看板</h2><p class="sub">${esc(state.day)} · ${clock(state.minute)} 回放 · 模拟数据</p></div>
    ${boardRefreshControls()}
    <p class="board-freshness"><span>销售数据截至 ${clock(data.snapshot.sales_watermark)}</span>
      <span>看板更新于 ${esc(boardTime(data.snapshot.generated_at))}</span></p>
  </div>
  ${liveConclusion(data.live_summary)}
  ${overview(data.pulse, data.experience)}
  <nav class="board-nav" aria-label="看板分区">
    ${data.footfall?'<a href="#footfall">预计到店客流</a>':''}
    <a href="#sales-detail">分时营业走势</a>
    ${data.merchandising?'<a href="#launch-performance">新品销售</a><a href="#offer-performance">优惠活动</a>':''}
    <a href="#store-events">现场情况补充</a><a href="#ads">投流计划与素材</a>
    <a href="#service">体验与履约</a><a href="#dimensions">成交明细</a>
  </nav>
  ${data.footfall ? footfallCard(data.footfall) : ''}
  ${trendCard(data.trends)}
  ${data.merchandising?`<div class="merchandising-grid">
    ${launchBoard(data.merchandising.launches)}${offerBoard(data.merchandising.promotions,data.ads)}</div>`:''}
  <section class="card" id="store-events"><div class="card-head"><h2>现场情况补充</h2>
    <button data-action="fact" class="quiet">补充现场</button></div>
    ${eventsHtml(data.events.rows.filter(event=>event.type!=='promotion'||event.source==='店主确认'))}</section>
  <section class="card" id="ads"><div class="card-head">
    <div><h2>投流计划与素材</h2><p class="sub">今日完整小时 · 截至 ${clock(data.ads.cutoff)}</p></div>
    <button data-action="ask-ads" class="quiet">与助手核查</button></div>
    ${adOverview(data.ads)}
    <div class="tabs"><button data-ad="plan" class="${adDimension==='plan'?'active':''}">计划</button>
    <button data-ad="creative" class="${adDimension==='creative'?'active':''}">素材</button></div>
    <div id="ad-table"></div><p class="source-note">广告报表按平台售券统计。到店核销计入门店营业额。</p>
  </section>
  ${serviceCard(data.experience,data.pulse.today.refund)}
  <section class="card" id="dimensions"><div class="card-head">
    <div><h2>成交明细</h2><p class="sub">${period==='hour'?'近一小时':'今日累计'} · ${dimension==='product'?'按售出数量排序':'按所选范围查看'}</p></div>
    <label class="sr-only" for="dimension">查看维度</label><select id="dimension">${options(state.dimensions,dimension)}</select></div>
    ${parent!=='全部' ? `<p class="muted">${esc(parent)} <button data-action="all-categories" class="quiet">返回全部</button></p>` : ''}
    <div id="dimension-table"></div>
    <p class="source-note">饮品按杯、其他商品按件。同一订单含多款商品时，会分别计入对应商品的订单数。</p>
  </section>`;
}
