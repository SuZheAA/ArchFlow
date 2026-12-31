const el=id=>document.getElementById(id);
const token=location.hash.slice(1), source=el('source'), seed=el('seed'), image=el('image');
const confirm=el('confirm'), open=el('open'), note=el('note');
let snapshot=null, busy=false;
function lock(on) {
  busy=on;
  source.disabled=on || source.options.length===0;
  el('reload').disabled=on;
  confirm.disabled=seed.disabled=on || !snapshot;
  el('submit').disabled=on || !snapshot || !confirm.checked || !seed.validity.valid;
}
function reset() {
  confirm.checked=false;
  open.hidden=true;
  el('recovery').open=false;
  el('recovery').hidden=true;
  el('ids').textContent='';
  open.removeAttribute('href');
  note.textContent='';
}
function clear() {
  reset();
  snapshot=null;
  seed.value='';
  for(const id of ['host','sha','prompt','meta']) el(id).textContent='';
  image.hidden=true;
  if(image.hasAttribute('src')) URL.revokeObjectURL(image.src);
  image.removeAttribute('src');
}
async function api(path, body) {
  const options={cache:'no-store', headers:{'X-Preview':token}};
  if(body) {
    options.method='POST';
    options.headers['Content-Type']='application/json';
    options.body=JSON.stringify(body);
  }
  const r=await fetch('/api/studio/'+path,options);
  if(!r.ok) throw Error('request');
  return r;
}
async function refresh() {
  if(busy) return;
  clear();
  lock(true);
  note.textContent='正在核对原图和配置…';
  try {
    if(!source.options.length) {
      const n=await (await api('sources')).json();
      for(let i=0;i<n;i++) source.add(new Option('视图 '+(i+1),String(i)));
    }
    const query='?index='+source.value;
    const data=await (await api('source'+query)).json();
    const blob=await (await api('image'+query)).blob();
    const sum=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer());
    if(Array.from(new Uint8Array(sum),b=>b.toString(16).padStart(2,'0')).join('')!==data.sha256)
      throw Error('digest');
    image.src=URL.createObjectURL(blob);
    await image.decode();
    image.hidden=false;
    el('host').textContent=(data.host==='rhino'?'Rhino':'SketchUp')+' · '+
      (data.projection==='perspective'?'透视':'平行');
    el('sha').textContent=data.sha256;
    el('prompt').textContent=data.prompt;
    el('meta').textContent='提示 v'+data.version+' · '+data.model;
    seed.value=String(data.seed);
    snapshot=data.configuration;
    note.textContent='已核对原图和登记摘要。';
  } catch {
    clear();
    note.textContent='无法核对原图或配置，请检查授权和本机服务。';
  } finally {lock(false);}
}
el('edit').onsubmit=async event=>{
  event.preventDefault();
  if(busy || el('submit').disabled || !snapshot) return;
  lock(true);
  reset();
  note.textContent='正在提交本机模拟任务…';
  try {
    const row=await (await api('submit',{source:Number(source.value),configuration:snapshot,
      seed:seed.valueAsNumber,confirmed:true})).json();
    if(!row.simulated) throw Error('mode');
    note.textContent=(row.created?'新建任务':'已有任务')+' · '+
      ({failed:'失败',running:'运行中',succeeded:'已完成'})[row.status]+' · '+row.run;
    if(row.status==='running') {
      el('ids').textContent='项目 '+row.project+' · 配置 '+row.configuration+
        ' · 任务 '+row.run+' · 尝试 '+row.attempt;
      el('recovery').hidden=false;
    }
    open.href='/?slot='+row.slot+'#'+token;
    open.hidden=false;
  } catch {
    clear();
    note.textContent='提交结果未确认，请重新核对。再次提交相同配置不会自动重试。';
  } finally {lock(false);}
};
source.onchange=refresh;
el('reload').onclick=refresh;
seed.oninput=()=>{reset();lock(busy);};
confirm.onchange=()=>lock(busy);
window.addEventListener('pagehide',clear);
window.addEventListener('pageshow',e=>{if(e.persisted) refresh();});
refresh();
