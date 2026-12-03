'use strict';
const escapeText=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const cashDaily=n=>'¥'+(n/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
(async()=>{try{
  const params=new URLSearchParams(location.search),id=params.get('report_id');if(!id)throw Error('链接缺少简报ID');
  const response=await fetch('/api/daily/report?id='+encodeURIComponent(id));if(!response.ok)throw Error('简报不存在');const r=await response.json(),s=r.sales;
  document.querySelector('#scope').textContent=`${r.business_date} · v${r.version} · ${r.context.as_of} · ${r.scenario} · 模拟数据 · 固定快照，不随当前看板改变`;
  document.querySelector('#links').innerHTML=r.evidence_links.map(e=>`<a href="?report_id=${encodeURIComponent(id)}&evidence_id=${encodeURIComponent(e.id)}">${escapeText(e.label)}</a>`).join('');
  document.querySelector('#sales').innerHTML=`<h2>门店净销售额 ${cashDaily(s.actual)}</h2><p>可比基线 ${cashDaily(s.baseline)} · 差额 ${cashDaily(s.delta)} · ${s.orders}单 · 成功退款 ${cashDaily(s.refund)}</p><p>质量：${escapeText(r.quality_note)}。抖音售券与广告归因额不并入门店额。</p>`;
  const select=document.createElement('select'),container=document.querySelector('#contributions');container.innerHTML='<h2>贡献维度</h2>';
  for(const g of r.contributors.groups){const option=document.createElement('option');option.value=g.key;option.textContent=g.label;select.append(option)}
  container.append(select);const table=document.createElement('div');table.className='table-wrap';container.append(table);
  const draw=()=>{const g=r.contributors.groups.find(x=>x.key===select.value);table.innerHTML=g?'<table><thead><tr><th>切片</th><th>本期</th><th>基线</th><th>变化</th><th>贡献</th></tr></thead><tbody>'+g.rows.map(x=>`<tr><td>${escapeText(x.name)}</td><td>${cashDaily(x.actual)}</td><td>${cashDaily(x.baseline)}</td><td>${cashDaily(x.delta)}</td><td>${x.score==null?'—':(x.score*100).toFixed(1)+'%'}</td></tr>`).join('')+'</tbody></table><p>同维度可核对加总；跨维度不可累加。变化不等于因果影响。</p>':'暂无可比贡献';};select.onchange=draw;draw();
  const eid=params.get('evidence_id')||id+':daily_sales';const raw=await fetch('/api/daily/evidence?report_id='+encodeURIComponent(id)+'&evidence_id='+encodeURIComponent(eid));
  const data=await raw.json();document.querySelector('#evidence').innerHTML='<h2>'+escapeText(data.label||'证据')+'</h2><pre>'+escapeText(JSON.stringify(data.payload||data,null,2))+'</pre>';
}catch(e){document.querySelector('#scope').textContent=e.message}})();
