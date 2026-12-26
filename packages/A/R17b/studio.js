const el=id=>document.getElementById(id);
const token=location.hash.slice(1), source=el('source'), seed=el('seed'), image=el('image');
const confirm=el('confirm'), open=el('open'), note=el('note');
let snapshot=null, busy=false;
const revision=el('revision'), parentSelect=el('parent'), reopen=el('reopen');
const parents=new Map();
let candidate=null;
function clearReceipt() {
  el('receipt').textContent='';
  reopen.hidden=true;
  reopen.removeAttribute('href');
}
function clearRevision() {
  candidate=null;
  revision.reset();
  validateText();
  revision.hidden=true;
  el('fields').disabled=true;
  el('candidate').textContent='';
  parentSelect.length=1;
  el('parentId').textContent='';
  clearReceipt();
}
function offer(row) {
  candidate={slot:row.slot,configuration:row.configuration,run:row.run,attempt:row.attempt};
  el('candidate').textContent=el('host').textContent+' · 种子 '+seed.value+' · 尝试 '+row.attempt;
  for(const [id,item] of parents) {
    if(item.source===snapshot) parentSelect.add(new Option(item.label,id));
  }
  open.target='_blank';
  open.rel='noopener';
  revision.hidden=false;
}
function validateText() {
  const problems=[];
  for(const [id,name] of [['reason','理由'],['comment','评语']]) {
    const input=el(id);
    const value=input.value.normalize('NFC');
    // 保留原输入，包含零宽连接符的组合表情不能静默拆分。
    let problem='';
    if(/[\p{Cc}\p{Cs}\p{Cf}]/u.test(value))
      problem=name+'含控制字符、隐藏格式或组合表情，请重新输入相关文字。';
    else if([...value.trim()].length>1000)
      problem=name+'规范化后超过 1000 字，请缩短。';
    if(problem) problems.push(problem);
    input.setAttribute('aria-invalid',String(!!problem));
  }
  el('validation').textContent=problems.join(' ');
  return !problems.length;
}
function updateSave() {
  const valid=validateText();
  el('parentId').textContent=parentSelect.value?'父版号 '+parentSelect.value:'';
  el('fields').disabled=busy || !candidate;
  el('save').disabled=!valid || busy || !candidate || !el('approve').checked ||
    !el('decision').value || !el('reason').value.trim() || !el('comment').value.trim();
}
revision.oninput=event=>{
  if(event.target!==el('approve')) el('approve').checked=false;
  clearReceipt();
  updateSave();
};
revision.onsubmit=async event=>{
  event.preventDefault();
  if(busy || !candidate || el('save').disabled || !validateText()) return;
  const selected=candidate;
  const data={...selected,confirmed:el('approve').checked,parent:parentSelect.value || null,
    decision:el('decision').value,reason:el('reason').value,comment:el('comment').value};
  lock(true);
  el('approve').checked=false;
  clearReceipt();
  el('receipt').textContent='正在保存并核对版本…';
  try {
    const row=await (await api('save',data)).json();
    if(candidate!==selected) return;
    if(!row.simulated) throw Error('mode');
    if(!parents.has(row.version)) {
      const label='种子 '+seed.value+' · '+el('decision').selectedOptions[0].textContent+
        ' · '+row.version.slice(0,12);
      parents.set(row.version,{source:snapshot,label});
      parentSelect.add(new Option(label,row.version));
    }
    el('receipt').textContent='已保存 · 项目 '+row.project+' · 版本 '+row.version;
    reopen.href='/?slot='+row.slot+'#'+token;
    reopen.hidden=false;
  } catch {
    if(candidate===selected) {
      parents.clear();
      clear();
      note.textContent='版本保存结果未确认。请重新核对授权和输入。原样重交会复用相同版本。';
    }
  } finally {lock(false);}
};
function lock(on) {
  busy=on;
  updateSave();
  source.disabled=on || source.options.length===0;
  el('reload').disabled=on;
  confirm.disabled=seed.disabled=on || !snapshot;
  el('submit').disabled=on || !snapshot || !confirm.checked || !seed.validity.valid;
}
function reset() {
  confirm.checked=false;
  clearRevision();
  open.removeAttribute('target');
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
    for(const item of data.parents??[]) {
      const label='已核对历史版 · 种子 '+item.seed+' · '+item.version.slice(0,12);
      parents.set(item.version,{source:snapshot,label});
    }
    note.textContent='已核对原图和登记摘要。';
  } catch {
    parents.clear();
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
    if(row.can_save && row.status==='succeeded') offer(row);
    open.hidden=false;
  } catch {
    parents.clear();
    clear();
    note.textContent='提交结果未确认，请重新核对。再次提交相同配置不会自动重试。';
  } finally {lock(false);}
};
source.onchange=refresh;
el('reload').onclick=refresh;
seed.oninput=()=>{reset();lock(busy);};
confirm.onchange=()=>lock(busy);
window.addEventListener('pagehide',()=>{parents.clear();clear();});
window.addEventListener('pageshow',e=>{if(e.persisted) refresh();});
refresh();
