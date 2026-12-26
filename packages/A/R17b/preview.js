const $ = id => document.getElementById(id);
const token = location.hash.slice(1);
const labels = {running:'执行中', failed:'失败', succeeded:'成功'};
const figures = ['original','output'].map(id => {
  const container = $(id);
  const button = container.querySelector('button');
  const area = container.querySelector('div');
  const name = id === 'original' ? '原图' : '结果';
  const image = container.querySelector('img');
  function zoom(on) {
    area.classList.toggle('large',on);
    button.textContent = on ? '适合窗口' : '放大'+name;
    button.setAttribute('aria-pressed',String(on));
  }
  button.onclick = () => zoom(!area.classList.contains('large'));
  return {
    id,
    reset() {
      image.hidden = button.disabled = true;
      if (image.hasAttribute('src')) URL.revokeObjectURL(image.src);
      image.removeAttribute('src');
      area.scrollTo(0,0);
      container.querySelector('small').textContent='';
      zoom(false);
    },
    async show(blob, size) {
      image.src = URL.createObjectURL(blob);
      await image.decode();
      container.querySelector('small').textContent = size.width+' × '+size.height;
      image.hidden = button.disabled = false;
    }
  };
});
const slot=$('slot'), attempt=$('attempt'), retry=$('retry'), status=$('status');
let menuEpoch=0;
async function labelVersions(id, version) {
  const epoch=menuEpoch;
  function label(option, value) {
    if (typeof value==='string' && /^[a-f0-9]{64}$/.test(value))
      option.textContent='任务 '+(option.index+1)+' · '+value.slice(0,8);
  }
  label(slot.options[Number(id)],version);
  for (const option of slot.options) {
    if (option.value===id) continue;
    if (menuEpoch!==epoch) return;
    try {
      const other=await (await api(option.value)).json();
      if (menuEpoch!==epoch) return;
      label(option,other.version);
    } catch {
      // A denied record keeps its neutral task number.
    }
  }
}
function clear() {
  ++menuEpoch;
  for (const option of slot.options) option.textContent='任务 '+(option.index+1);
  figures.forEach(f=>f.reset());
  $('output').querySelector('span').hidden=false;
  $('detail').textContent='';
  $('snapshot').hidden=true;
  for(const id of ['version','brief','model','settings','choice','recorded']) $(id).textContent='';
  retry.hidden=true;
}
async function api(path, method='GET') {
  const r=await fetch('/api/'+path,{method,cache:'no-store',headers:{'X-Preview':token}});
  if (!r.ok) throw Error('无法核验该任务。请检查授权、文件和最新尝试号。');
  return r;
}
let busy=false;
async function load(mode) {
  if (busy) return;
  busy=true;
  clear();
  const actions=[slot,attempt,$('refresh'),retry];
  actions.forEach(a=>a.disabled=true);
  status.textContent=mode==='retry'?'已请求新尝试…':'正在核验文件…';
  try {
    if (!slot.options.length) {
      const n=await (await api('count')).json();
      const initial=new URLSearchParams(location.search).get('slot');
      if(initial!==null && (!/^(0|[1-9]\d*)$/.test(initial) || Number(initial)>=n))
        throw Error('slot');
      for(let i=0;i<n;i++) slot.add(new Option('任务 '+(i+1),String(i)));
      if(initial!==null) slot.value=initial;
    }
    const id=slot.value;
    const r=mode==='retry' ? await api(id+'/'+attempt.value+'/retry','POST')
      : await api(id+(mode==='select'?'?number='+attempt.value:''));
    const data=await r.json();
    attempt.replaceChildren(...data.attempts.map(a=>
      new Option('#'+a.number+' · '+labels[a.status],a.number,false,a.number===data.selected)));
    const row=data.attempts[data.selected-1];
    const blobs=await Promise.all(figures.map(async f=>data[f.id]?
      (await api(id+'/'+row.number+'/'+f.id)).blob():null));
    for(let i=0;i<figures.length;i++) {
      if(blobs[i]) await figures[i].show(blobs[i],data[figures[i].id]);
    }
    $('output').querySelector('span').hidden=!!data.output;
    $('detail').textContent=[data.host==='rhino'?'Rhino':'SketchUp',
      data.projection==='perspective'?'透视':'平行',data.run].join(' · ');
    if (data.version) {
      $('version').textContent=data.version;
      $('brief').textContent=data.brief_version==null?'未提供':'v'+data.brief_version;
      $('model').textContent=data.model?
        [data.model.model_id,data.model.revision].filter(Boolean).join(' · '):'未提供';
      $('settings').textContent=Array.isArray(data.settings)
        ? data.settings.map(s=>(s.name==='seed'?'种子':s.name)+' '+s.value).join(' · ') || '无参数'
        : '未提供';
      const choices=new Map([['keep','保留'],['revise','修改'],['reject','舍弃']]);
      $('choice').textContent=choices.get(data.decision)??'未提供';
      const stamp=data.recorded_at;
      $('recorded').textContent=typeof stamp==='string' &&
        /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$/.test(stamp)
        ? stamp.replace('T',' ').replace('Z',' UTC') : '未记录';
      $('snapshot').hidden=false;
      void labelVersions(id,data.version);
    }
    status.textContent=[data.archived?'已归档 · 只读':data.stale?'配置已换版 · 只读':null,'尝试 #'+row.number,labels[row.status],row.error,
      data.effective?'有效结果 #'+data.effective:'暂无有效结果',
      '本次迟到回执 '+row.late+' 条'].filter(Boolean).join(' · ');
    retry.hidden=!data.retryable;
  } catch {
    clear();
    attempt.replaceChildren();
    status.textContent='未能验证授权、文件或尝试状态。请刷新后核对，系统不会自动重试。';
  } finally {
    actions.forEach(a=>a.disabled=false);
    busy=false;
  }
}
slot.onchange=()=>load('latest');
attempt.onchange=()=>load('select');
$('refresh').onclick=()=>load('latest');
retry.onclick=()=>load('retry');
window.addEventListener('pagehide',clear);
window.addEventListener('pageshow',e=>{if(e.persisted) load('latest')});
load('latest');
