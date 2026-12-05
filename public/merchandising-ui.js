'use strict';

const offerStatus = {not_started:'未开始', met:'符合进度', below:'低于进度', partial:'数据待同步'};

function offerStatusText(row) {
  if(row.progress===1 && row.status==='met') return '达标';
  if(row.progress===1 && row.status==='below') return '未达标';
  return offerStatus[row.status];
}

function launchTrend(row) {
  const points = row.trend.slice(-8);
  const scale = Math.max(1,...points.map(point=>Math.abs(point.net_fen)));
  if (!points.length) return '';
  return '<ol class="launch-trend" aria-label="新品分时净销售额">'+points.map(point=>{
    const label=clock(point.at).split(':')[0]+'时';
    return `<li title="${esc(label)} · 净销售额 ${cash(point.net_fen)}">
      <span class="launch-bar" aria-hidden="true"><i class="${point.net_fen<0?'return':''}" style="--height:${Math.abs(point.net_fen)/scale*100}%"></i></span>
      <span>${esc(label)}<span class="sr-only"> 净销售额 ${cash(point.net_fen)}</span></span></li>`;
  }).join('')+'</ol>';
}

function launchBoard(result) {
  return `<section class="card merchandising-card" id="launch-performance">
    <div class="card-head"><div><h2>新品销售</h2><p class="sub">今日净销售额 · 最近分时趋势</p></div>
    <button class="quiet" data-action="review-launches">复盘新品 ↗</button></div>
    ${result.status==='partial' ? '<p class="notice">今日交易尚未同步完整。</p>' : ''}
    ${result.rows.map(row=>`<article class="launch-row">
      <div class="launch-item"><h3>${esc(row.name)}</h3>
        <small>上市第 ${row.age_days} 天 · ${esc(row.category2)}</small>
        <b>${cash(row.net_fen)}</b><small>${row.orders} 笔成交 · 品类净额占比 ${pct(row.category_share)}</small></div>
      <div class="launch-chart">${launchTrend(row)}
        <small>${row.previous && result.status==='ok'
          ? '较上周同一时点 '+delta(row.net_fen-row.previous.net_fen)
          : '同期参照待齐全'}</small></div>
      <button class="conclusion-link" data-launch-review="${esc(row.name)}">查去留</button>
    </article>`).join('') || '<p class="muted">当前没有新品记录。</p>'}
  </section>`;
}

function offerBoard(result) {
  return `<section class="card merchandising-card" id="offer-performance">
    <div class="card-head"><div><h2>优惠活动</h2><p class="sub">按当前活动进度对照目标</p></div>
    <button class="quiet" data-action="review-offers">复盘活动 ↗</button></div>
    ${result.rows.map(row=>`<article class="offer-row">
      <div class="offer-heading"><div><h3>${esc(row.name)}</h3>
        <small>${clock(row.starts)}–${clock(row.ends)} · ${esc(row.channel)} · ${esc(row.category)}</small>
      </div><span class="offer-status ${esc(row.status)}">${esc(offerStatusText(row))}</span></div>
      <div class="offer-metrics">
        <div><span>优惠成交订单</span><b>${row.orders} 单</b><small>当前目标 ${row.elapsed_goal_orders} 单</small></div>
        <div><span>优惠商品净额</span><b>${cash(row.net_fen)}</b><small>当前目标 ${cash(row.elapsed_goal_net_fen)}</small></div>
        <div><span>商家承担优惠</span><b>${cash(row.discount_fen)}</b><small>该场已使用优惠</small></div>
        <div><span>同范围净额较同期</span><b class="${row.compare_pct>0?'positive':row.compare_pct<0?'negative':''}">${row.compare_pct>0?'+':''}${pct(row.compare_pct)}</b>
          <small>${row.compare_net_fen!=null?'同期净额 '+cash(row.compare_net_fen):'暂缺可比数据'}</small></div>
      </div>
      <div class="offer-foot"><span>${esc(row.advice)}</span>
        <button class="conclusion-link" data-offer-review="${esc(row.name)}">查本活动</button></div>
    </article>`).join('') || '<p class="muted">当前没有可见的优惠活动。</p>'}
    <p class="source-note">目标按营业时段进度分摊。同期净额比较用于观察，包括同范围的优惠和原价销售。</p>
  </section>`;
}

function merchandisingReviewHtml(reviews) {
  if(!reviews)return '';
  const launches = reviews.launches;
  const promotions = reviews.promotions;
  const launchRows = launches?.rows || [];
  const offerRows = promotions?.rows || [];
  const launchSummary = launchRows.map(row=>`<div class="mini-facts">
    <b>${esc(row.name)}</b> · ${esc(row.recommendation)}
    <p>${cash(row.net_fen)} · ${row.orders} 单 · ${row.complete_days} 个完整观察日</p>
    <small>同档「${esc(row.peer_name)}」 ${row.peer_net_fen===null?'暂无':cash(row.peer_net_fen)}
      · 金额退款率 ${pct(row.refund_rate)} · 扣原料后余额 ${cash(row.ingredient_balance_fen)}</small>
    ${row.complete_day_change_fen===null?'':`<small>最近与最初三个完整日的日均净额差 ${delta(row.complete_day_change_fen)}</small>`}
    ${row.repeat_sample?.identified_buyers?`<small>本窗口可识别顾客 ${row.repeat_sample.identified_buyers} 位，${row.repeat_sample.repeat_buyers} 位重复购买
      · 识别订单 ${row.repeat_sample.linked_orders}/${row.orders}</small>`:''}
    <p>${esc(row.action)}</p></div>`).join('');
  const offerSummary = offerRows.map(row=>`<div class="mini-facts"><b>${esc(row.day)} · ${esc(row.name)}</b>
    <p>${esc(offerStatusText(row))} · 优惠成交 ${row.orders}/${row.elapsed_goal_orders} 单 · 商家优惠 ${cash(row.discount_fen)}</p>
    <small>关联商品净额 ${cash(row.net_fen)} · 同范围净额 ${cash(row.scope_net_fen)} · 较同期 ${pct(row.compare_pct)}</small>
    ${row.control.length?`<small>可比日 ${row.control.map(sample=>esc(sample.day)).join('、')}</small>`:''}
    <p>${esc(row.advice)}</p></div>`).join('');
  return (launchRows.length ? `<details><summary>新品去留与开发建议</summary>${launchSummary}
    <p>${esc(launches.new_product_idea)}</p><p class="source-note">${esc(launches.note)}</p></details>`:'')+
    (offerRows.length ? `<details><summary>优惠活动效果及下次建议</summary>${offerSummary}
    <p class="source-note">${esc(promotions.note)}</p></details>`:'');
}
