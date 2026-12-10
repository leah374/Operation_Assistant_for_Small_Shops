'use strict';

const offerStatus = {not_started:'未开始', met:'符合进度', below:'低于进度', partial:'数据待同步'};

function offerStatusText(row) {
  if(row.progress===1 && row.status==='met') return '达标';
  if(row.progress===1 && row.status==='below') return '未达标';
  return offerStatus[row.status];
}

let launchTrendMode = 'daily';

function launchHourlyTrend(row) {
  const points = row.trend;
  const unit = row.sale_unit || '件';
  const scale = Math.max(1,...points.map(point=>point.units));
  if (!points.length) return '<p class="muted">今日暂无可用时段。</p>';
  return '<ol class="launch-trend" aria-label="今日分时销量">'+points.map(point=>{
    const label=clock(point.at).split(':')[0]+'时';
    const description=label+' · 售出 '+point.units+' '+unit;
    return `<li title="${esc(description)}">
      <span class="launch-bar" aria-hidden="true"><i style="--height:${point.units/scale*100}%"></i></span>
      <span>${esc(label)}<span class="sr-only"> 售出 ${point.units} ${esc(unit)}</span></span></li>`;
  }).join('')+'</ol>';
}

function launchDailyTrend(row) {
  const points = (row.daily_units || []).map((point,index)=>({...point,age:index+1}));
  if (!points.length) return '';
  const average = row.category_launch_average || [];
  const averageLabel = '同类新品历史均值';
  const sampleCounts = [...new Set(average.map(point=>point.sample_count))].sort((a,b)=>a-b);
  const sampleLabel = sampleCounts.length>1?sampleCounts[0]+'–'+sampleCounts.at(-1):sampleCounts[0];
  const unit = row.sale_unit || '件';
  const peak = Math.ceil(Math.max(2,...points.concat(average).map(point=>point.units)));
  const x = age=>points.length===1?145:28+(age-1)/(points.length-1)*250;
  const y = units=>62-units/peak*47;
  const ages=[...new Set([1,Math.ceil(points.length/2),points.length])];
  const volume = value=>value.toLocaleString('zh-CN',{maximumFractionDigits:1})+' '+unit;
  const description = (name,series)=>name+' '+series.map(point=>`第 ${point.age} 天 ${volume(point.units)}`).join('，');
  const label = [description(row.name,points),average.length?description(averageLabel,average):''].filter(Boolean).join('。');

  function drawSeries(name,series,variant) {
    const lines=series.map((point,index)=>{
      const previous=series[index-1];
      if(previous?.age!==point.age-1)return '';
      return `<path class="launch-series${point.partial?' launch-partial':''}"
        d="M${x(previous.age)} ${y(previous.units)}L${x(point.age)} ${y(point.units)}"/>`;
    }).join('');
    const markers=series.map(point=>{
      const subject=point.day?`（${point.day}）`:'';
      const samples=point.sample_count?` · ${point.sample_count} 款样本`:'';
      const cutoff=point.partial?' · 截至看板时点':'';
      return `<circle class="${point.partial?'is-partial':''}" cx="${x(point.age)}" cy="${y(point.units)}" r="2.6">
        <title>${esc(`${name} · 上市第 ${point.age} 天${subject} · ${volume(point.units)}${samples}${cutoff}`)}</title>
      </circle>`;
    }).join('');
    return `<g class="launch-trend-${variant}">${lines}${markers}</g>`;
  }

  return `<div class="launch-legend">
    <span><i></i>本品</span>
    ${average.length?`<span><i class="launch-peer-swatch"></i>${averageLabel} · ${sampleLabel} 款</span>`:
      '<span>同类新品样本不足</span>'}
    <span class="launch-axis-unit">${esc(unit)}/天</span>
  </div>
  <svg class="launch-line" viewBox="0 0 300 85" role="img" aria-label="${esc(label)}">
    <path class="launch-gridline" d="M28 62H278 M28 15H278"/>
    <text x="5" y="19">${peak}</text><text x="5" y="66">0</text>
    ${average.length?drawSeries(averageLabel,average,'peer'):''}
    ${drawSeries(row.name,points,'current')}
    ${ages.map(age=>`<text x="${x(age)}" y="79" text-anchor="middle">第${age}天</text>`).join('')}
  </svg>`;
}

function launchBoard(result) {
  const hourly=launchTrendMode==='hourly';
  return `<section class="card merchandising-card" id="launch-performance">
    <div class="card-head"><div><h2>新品销售</h2><p class="sub">今日成交 · 上市以来销量</p></div>
    <button class="quiet" data-action="review-launches">复盘新品 ↗</button></div>
    <div class="tabs launch-period" role="group" aria-label="新品销量时间粒度">
      <button type="button" data-launch-trend="daily" class="${hourly?'':'active'}" aria-pressed="${!hourly}">上市以来 · 按天</button>
      <button type="button" data-launch-trend="hourly" class="${hourly?'active':''}" aria-pressed="${hourly}">今日分时</button>
    </div>
    ${result.status==='partial' ? '<p class="notice">今日交易尚未同步完整。</p>' : ''}
    ${result.rows.map(row=>`<article class="launch-row">
      <div class="launch-item"><h3>${esc(row.name)}</h3>
        <small>上市第 ${row.age_days} 天 · ${esc(row.category2)}</small>
        <b>${cash(row.net_fen)}</b><small>售出 ${row.units} ${esc(row.sale_unit || '件')} · ${row.orders} 单</small></div>
      <div class="launch-chart">${hourly?launchHourlyTrend(row):launchDailyTrend(row)}</div>
      <button class="conclusion-link" data-launch-review="${esc(row.name)}">查去留</button>
    </article>`).join('') || '<p class="muted">当前没有新品记录。</p>'}
    ${!hourly&&result.rows.some(row=>row.daily_units?.at(-1)?.partial)?
      `<p class="source-note">虚线表示分时累计，历史均值也只计算截至 ${clock(result.watermark)} 的销量。</p>`:''}
  </section>`;
}

function adOfferBoard(ads) {
  const plan=ads?.groups.plan.find(row=>row.name==='双杯到店券'&&row.spend>0);
  if(!plan)return '';
  return `<article class="offer-row">
    <div class="offer-heading"><div><h3>${esc(plan.name)}</h3>
      <small>抖音到店 · 投流数据截至 ${clock(ads.cutoff)}</small>
    </div><span class="offer-status">投流券活动</span></div>
    <div class="offer-metrics">
      <div><span>平台归因售券额</span><b>${cash(plan.actual)}</b></div>
      <div><span>平台归因转化</span><b>${plan.conversions} 次</b></div>
      <div><span>投流花费</span><b>${cash(plan.spend)}</b></div>
      <div><span>平台投产比</span><b>${plan.roas.toFixed(2)}</b></div>
    </div>
    <div class="offer-foot"><span>到店核销后计入门店销售额。</span>
      <button type="button" class="conclusion-link" data-ad-plan="${esc(plan.name)}">查投流表现</button></div>
  </article>`;
}

function offerBoard(result, ads) {
  const adOffer=adOfferBoard(ads);
  return `<section class="card merchandising-card" id="offer-performance">
    <div class="card-head"><div><h2>优惠活动</h2><p class="sub">门店优惠与投流券表现</p></div>
    <button class="quiet" data-action="review-offers">复盘活动 ↗</button></div>
    ${result.rows.map(row=>`<article class="offer-row">
      <div class="offer-heading"><div><h3>${esc(row.name)}</h3>
        <small>${clock(row.starts)}–${clock(row.ends)} · ${esc(row.channel)} · ${esc(row.category)}</small>
      </div><span class="offer-status ${esc(row.status)}">${esc(offerStatusText(row))}</span></div>
      <div class="offer-metrics">
        <div><span>优惠成交订单</span><b>${row.orders} 单</b><small>当前目标 ${row.elapsed_goal_orders} 单</small></div>
        <div><span>优惠商品净额</span><b>${cash(row.net_fen)}</b><small>当前目标 ${cash(row.elapsed_goal_net_fen)}</small></div>
        <div><span>商家承担优惠</span><b>${cash(row.discount_fen)}</b><small>该场已使用优惠</small></div>
        <div><span>同范围净销售额</span><b>${cash(row.scope_net_fen)}</b><small>含原价和优惠成交</small></div>
      </div>
      ${row.compare_net_fen!=null ? `<details class="offer-comparison"><summary>看历史同期</summary>
        <p>同期净额 ${cash(row.compare_net_fen)} · 变化 ${row.compare_pct>0?'+':''}${pct(row.compare_pct)}</p></details>` : ''}
      <div class="offer-foot"><span>${esc(row.advice)}</span>
        <button class="conclusion-link" data-offer-review="${esc(row.name)}">查本活动</button></div>
    </article>`).join('')}
    ${result.rows.length?'<p class="source-note">门店优惠目标按活动已过时间分摊。</p>':''}
    ${adOffer}
    ${!result.rows.length&&!adOffer?'<p class="muted">当前没有可见的优惠活动。</p>':''}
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
