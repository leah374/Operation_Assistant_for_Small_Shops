let windSectionConfig = null;

async function showWindSections() {
  windSectionConfig = await api('/api/wind/sections');
  renderWindSectionConfig();
}

function renderWindSectionConfig() {
  const sections = windSectionConfig.sections;
  modal('板块配置', `<form id="wind-config-form">
    <p class="source-note">顺序、显示状态和条数保存后立即生效。每天 06:00 按搜索词查找前一天的信息。</p>
    <div class="wind-config-list">
      ${sections.map((section,index)=>`<fieldset class="wind-config-section" data-wind-config-section>
        <legend>${esc(section.title || '新增板块')}</legend>
        <div class="wind-config-fields">
          <label>板块名称<input name="title" value="${esc(section.title)}" required maxlength="22"></label>
          <label>最多展示条数<input name="limit" type="number" value="${section.limit}" required min="1" max="15"></label>
          <label class="wind-config-wide">想关注的信息<textarea name="need" rows="2" maxlength="160"
            placeholder="例如：学校和商圈有哪些活动，会影响午间客流">${esc(section.need)}</textarea></label>
          <label class="wind-config-wide">搜索词<input name="query" value="${esc(section.query)}" maxlength="100"
            placeholder="例如：清华大学 校园活动 五道口" ${section.id.startsWith('custom-')?'required':''}></label>
        </div>
        <div class="wind-config-actions">
          <label><input type="checkbox" name="enabled" ${section.enabled?'checked':''}> 展示板块</label>
          <button type="button" class="quiet" data-wind-config-action="up" data-index="${index}"
            aria-label="上移 ${esc(section.title)}" ${index===0?'disabled':''}>上移</button>
          <button type="button" class="quiet" data-wind-config-action="down" data-index="${index}"
            aria-label="下移 ${esc(section.title)}" ${index===sections.length-1?'disabled':''}>下移</button>
          <button type="button" class="quiet" data-wind-config-action="remove" data-index="${index}"
            aria-label="移除 ${esc(section.title)}" ${sections.length===1?'disabled':''}>移除</button>
        </div>
      </fieldset>`).join('')}
    </div>
    <div class="wind-config-footer">
      <button type="button" class="outline" data-action="wind-add-section" ${sections.length===12?'disabled':''}>＋ 新增板块</button>
      <button type="submit" class="primary">保存板块</button>
    </div>
  </form>`);
}

function readWindSectionConfig() {
  const fields = document.querySelectorAll('[data-wind-config-section]');
  windSectionConfig.sections = Array.from(fields,(row,index)=>({
    id:windSectionConfig.sections[index].id,
    title:row.querySelector('[name="title"]').value.trim(),
    need:row.querySelector('[name="need"]').value.trim(),
    query:row.querySelector('[name="query"]').value.trim(),
    limit:row.querySelector('[name="limit"]').valueAsNumber,
    enabled:row.querySelector('[name="enabled"]').checked,
  }));
  return windSectionConfig.sections;
}

function changeWindSection(button) {
  const rows = readWindSectionConfig();
  const index = Number(button.dataset.index);
  const action = button.dataset.windConfigAction;
  const target = action==='up'?index-1:action==='down'?index+1:index;
  if(action==='remove'&&rows.length>1)rows.splice(index,1);
  if(target!==index&&rows[target])[rows[index],rows[target]]=[rows[target],rows[index]];
  renderWindSectionConfig();
  document.querySelectorAll('[data-wind-config-section]')[Math.min(target,rows.length-1)]
    ?.querySelector('[name="title"]').focus();
}

function addWindSection() {
  const rows = readWindSectionConfig();
  if(rows.length>=12)return;
  rows.push({id:'custom-'+crypto.randomUUID(),title:'',need:'',query:'',limit:5,enabled:true});
  renderWindSectionConfig();
  document.querySelector('.wind-config-section:last-child [name="title"]').focus();
}

async function saveWindSections() {
  readWindSectionConfig();
  windSectionConfig = await api('/api/wind/sections',windSectionConfig);
  $('#modal').close();
  await refreshWind();
  toast('板块配置已保存');
}
