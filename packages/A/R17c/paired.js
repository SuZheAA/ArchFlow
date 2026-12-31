const el=id=>document.getElementById(id);
const token=location.hash.slice(1);
const slot=el('slot'), panel=el('panel'), statusBox=el('status'), opacity=el('opacity');
const labels={N:'无控制',C:'边缘控制',D:'深度控制'};
const label=row=>labels[row.arm]+' · '+(row.repeat==='cold'?'冷启动':'热运行');
const reference=el('reference');
let pins=null, selected=-1, activeRead=0;
let versions=[], generation=0, images=[], timer, expires=0;
const hash=s=>typeof s==='string' && /^[a-f0-9]{64}$/.test(s);

function lock(on) {
  el('select').disabled=on;
  el('find').disabled=on || !versions.length;
  el('key').disabled=on || !versions.length;
}
function erase(message,failed=false) {
  generation++;
  clearTimeout(timer);
  expires=0;
  panel.hidden=true;
  panel.classList.remove('large');
  el('toggle').textContent='放大两张图';
  el('toggle').setAttribute('aria-pressed','false');
  images.forEach(x=>x.close());
  images=[];
  for(const id of ['source','result']) el(id).width=512;
  for(const id of ['version','digest','numbers','kind','value']) el(id).textContent='';
  for(const id of ['leftCaption','rightCaption','leftVersion','leftDigest','leftNumbers','difference']) el(id).textContent='';
  el('leftInfo').hidden=true;
  el('recipe').replaceChildren();
  el('leftRecipe').replaceChildren();
  opacity.value='0';
  pins=null;
  selected=-1;
  el('pinPanel').hidden=true;
  for(const id of ['near','far','coords']) el(id).textContent='';
  for(const id of ['near','far']) el(id).setAttribute('aria-pressed','false');
  statusBox.textContent=message;
  statusBox.dataset.failed=failed?'yes':'no';
}
function timeout() {
  if(expires && Date.now()>=expires) {
    erase('显示已到期，请重新核对。',true);
    return true;
  }
  return false;
}
function paint() {
  if(timeout() || !images.length) return;
  const alpha=images.length===3?Number(opacity.value)/100:0;
  el('value').textContent=images.length===3?opacity.value+'%':'';
  ['source','result'].forEach((id,i)=>{
    const ctx=el(id).getContext('2d');
    ctx.globalAlpha=1;
    ctx.drawImage(images[i],0,0);
    if(alpha) {
      ctx.globalAlpha=alpha;
      ctx.drawImage(images[2],0,0);
    }
    if(pins && selected>=0) {
      const {x,y}=pins[selected];
      ctx.globalAlpha=1;
      ctx.beginPath();
      ctx.arc(x+.5,y+.5,11,0,Math.PI*2);
      ctx.strokeStyle='#192229';
      ctx.lineWidth=6;
      ctx.stroke();
      ctx.strokeStyle='#ffdd44';
      ctx.lineWidth=3;
      ctx.stroke();
    }
  });
}
function checkPins(item, layer, display) {
  if(item.arm!=='D') {
    if(item.pins!==null) throw Error('unexpected pins');
    return;
  }
  const pair=item.pins;
  if(!Array.isArray(pair) || pair.length!==2 || !(pair[0].gray>pair[1].gray)) throw Error('depth');
  const mask=document.createElement('canvas');
  mask.width=mask.height=512;
  const ctx=mask.getContext('2d');
  ctx.drawImage(layer,0,0);
  for(const {x,y,gray} of pair) {
    if(![x,y].every(v=>Number.isInteger(v)&&v>=0&&v<512)) throw Error('coordinates');
    const [r,g,b,a]=ctx.getImageData(x,y,1,1).data;
    if(a!==255 || r!==gray || g!==gray || b!==gray) throw Error('pin');
  }
  mask.width=0;
  if(!display) return;
  pins=pair;
  el('pinPanel').hidden=false;
  el('near').textContent='近点 · 灰度 '+pair[0].gray;
  el('far').textContent='远点 · 灰度 '+pair[1].gray;
}
function mark(index) {
  if(timeout() || !pins) return;
  selected=selected===index?-1:index;
  ['near','far'].forEach((id,i)=>el(id).setAttribute('aria-pressed',String(selected===i)));
  el('coords').textContent=selected<0?'':'列 '+pins[selected].x+'，行 '+pins[selected].y+'（从 0 开始）';
  paint();
  focusPoint();
}
function focusPoint() {
  if(!pins || selected<0) return;
  const point=pins[selected];
  for(const box of crops) {
    const canvas=box.querySelector('canvas');
    box.scrollTo((point.x+.5)*canvas.clientWidth/512-box.clientWidth/2,
                 (point.y+.5)*canvas.clientHeight/512-box.clientHeight/2);
  }
}
el('near').onclick=()=>mark(0);
el('far').onclick=()=>mark(1);
async function api(path) {
  const response=await fetch('/api/paired/'+path,{headers:{'X-Preview':token},cache:'no-store'});
  if(!response.ok) throw Error('read');
  return response.json();
}
function choices() {
  const current=slot.selectedIndex;
  reference.replaceChildren(new Option('原输入','input'));
  versions.forEach((row,i)=>{
    if(i!==current) reference.add(new Option(label(row),String(i)));
  });
}
function validateRecipe(item) {
  const r=item.recipe;
  const model=(value,name)=>typeof value==='string' && value.startsWith(name+'@') &&
    /^[0-9a-f]{40}$/.test(value.slice(name.length+1));
  if(!model(r.base,'stabilityai/stable-diffusion-xl-base-1.0') || !hash(r.prompt_version) ||
     !Number.isInteger(r.planned_steps) || !Number.isInteger(item.steps) ||
     item.steps<1 || item.steps>r.planned_steps || !Number.isFinite(r.guidance) ||
     !Number.isFinite(r.strength) || r.strength<=0 || r.strength>1 ||
     r.scheduler!=='EulerDiscreteScheduler') throw Error('settings');
  const c=r.control;
  if(item.arm==='N') {
    if(c!==null) throw Error('unexpected control');
  } else {
    const mode=item.arm==='C'?'canny':'depth';
    if(!model(c.model,'diffusers/controlnet-'+mode+'-sdxl-1.0') ||
       ![c.scale,c.start,c.end].every(Number.isFinite) || c.scale<0 ||
       c.start<0 || c.start>=c.end || c.end>1) throw Error('control');
  }
}
function showRecipe(id,item) {
  const r=item.recipe, c=r.control;
  const fields=[
    ['含提示的原配置 SHA-256',r.prompt_version],
    ['底模与修订',r.base],
    ['调度器',r.scheduler],
    ['设置步数 / 有效步数',r.planned_steps+' / '+item.steps],
    ['重绘强度 / 引导系数',r.strength+' / '+r.guidance],
    ['条件模型与修订',c?c.model:'无控制']
  ];
  if(c) fields.push(['控制权重 / 起止比例',c.scale+' / '+c.start+' 至 '+c.end]);
  for(const [name,value] of fields) {
    const term=document.createElement('dt'), description=document.createElement('dd');
    term.textContent=name;
    description.textContent=value;
    el(id).append(term,description);
  }
}
async function frame(row) {
  const item=await api('frame?version='+row.version);
  if(item.version!==row.version || item.sha256!==row.output_sha256 ||
     item.arm!==row.arm || item.repeat!==row.repeat || (item.layer===null)!==(row.arm==='N') ||
     !Number.isInteger(item.valid_seconds) || item.valid_seconds<1 || item.valid_seconds>900 ||
     ![item.seed,item.steps,item.seconds,item.allocated_mib].every(Number.isFinite)) throw Error('pair');
  validateRecipe(item);
  return item;
}
async function decode(raw, owned) {
  if(typeof raw!=='string' || !raw || raw.length>3000000) throw Error('png');
  const bytes=Uint8Array.from(atob(raw),c=>c.charCodeAt(0));
  const image=await createImageBitmap(new Blob([bytes],{type:'image/png'}));
  owned.push(image);
  if(image.width!==512 || image.height!==512) throw Error('size');
  return image;
}
function numbers(item) {
  return '种子 '+item.seed+' · 有效步数 '+item.steps+' · 原耗时 '+item.seconds+
    ' 秒 · 原分配显存峰值 '+item.allocated_mib+' MiB';
}
function difference(left,right) {
  const canvas=document.createElement('canvas');
  canvas.width=canvas.height=512;
  const ctx=canvas.getContext('2d',{willReadFrequently:true});
  const [a,b]=[left,right].map(image=>{
    ctx.clearRect(0,0,512,512);
    ctx.drawImage(image,0,0);
    return ctx.getImageData(0,0,512,512).data;
  });
  canvas.width=0;
  let count=0;
  for(let i=0;i<a.length;i+=4) {
    if(a[i+3]!==255 || b[i+3]!==255) throw Error('alpha');
    if(a[i]!==b[i] || a[i+1]!==b[i+1] || a[i+2]!==b[i+2]) count++;
  }
  return count;
}
async function show(reload=false) {
  erase('正在重新核对六次调用与文件…');
  const turn=generation;
  activeRead=turn;
  const decoded=[];
  const focused=document.activeElement;
  lock(true);
  try {
    if(reload || !versions.length) {
      const rows=await api('list');
      if(turn!==generation) return;
      if(rows.length!==6 || new Set(rows.map(r=>r.version)).size!==6 ||
         rows.some((r,i)=>r.arm!=='NNCCDD'[i] || r.repeat!==(i%2?'warm':'cold') ||
                   !hash(r.version) || !hash(r.output_sha256))) throw Error('list');
      versions=rows;
      slot.replaceChildren(...rows.map((row,i)=>new Option(label(row),String(i))));
      choices();
    }
    const index=slot.selectedIndex, row=versions[index];
    const start=Date.now();
    const choice=reference.value;
    const other=choice==='input'?null:versions[Number(choice)];
    if(choice!=='input' && (!other || other===row || choice==='')) throw Error('selection');
    const item=await frame(row);
    if(turn!==generation) return;
    const left=other?await frame(other):null;
    if(turn!==generation) return;
    // 两次读取各自复核整个固定批次。只有同一份输入和配对参数才可对照。
    if(left) {
      if(!item.source || typeof item.source!=='string' || item.source.length>3000000 ||
         left.source!==item.source || left.seed!==item.seed || left.steps!==item.steps) throw Error('batch');
      const common=['base','prompt_version','planned_steps','scheduler','guidance','strength'];
      const a=left.recipe.control, b=item.recipe.control;
      if(common.some(k=>left.recipe[k]!==item.recipe[k]) ||
         (a && b && (['scale','start','end'].some(k=>a[k]!==b[k]) ||
                     (left.arm===item.arm && a.model!==b.model)))) throw Error('different settings');
      if(left.sha256===item.sha256 && left.result!==item.result) throw Error('duplicate output');
      await decode(item.source,decoded);
      decoded.pop().close();
      if(turn!==generation) return;
      const layer=left.arm==='N'?null:await decode(left.layer,decoded);
      if(turn!==generation) return;
      checkPins(left,layer,false);
      if(layer) decoded.pop().close();
    }
    for(const raw of [left?left.result:item.source,item.result,...(row.arm==='N'?[]:[item.layer])]) {
      await decode(raw,decoded);
      if(turn!==generation) return;
    }
    checkPins(item,decoded[2],true);
    const changed=left?difference(decoded[0],decoded[1]):0;
    expires=start+Math.min(item.valid_seconds,left?left.valid_seconds:900)*1000;
    if(slot.selectedIndex!==index || reference.value!==choice || expires<=Date.now()) throw Error('stale');
    timer=setTimeout(()=>erase('显示已到期，请重新核对。',true),expires-Date.now());
    images=decoded.splice(0);
    el('kind').textContent={N:'本次没有控制条件',C:'红色边缘叠加',D:'灰度深度叠加，忽略掩膜外背景'}[item.arm];
    opacity.disabled=item.arm==='N';
    el('version').textContent=item.version;
    el('digest').textContent=item.sha256;
    el('numbers').textContent=numbers(item);
    showRecipe('recipe',item);
    el('rightCaption').textContent='当前输出 · '+label(item);
    el('leftCaption').textContent=left?'对照输出 · '+label(left):'原输入';
    if(left) {
      el('leftVersion').textContent=left.version;
      el('leftDigest').textContent=left.sha256;
      el('leftNumbers').textContent=numbers(left);
      showRecipe('leftRecipe',left);
      el('difference').textContent=changed+' / 262144 个像素的 RGB 不同。按两份输出原尺寸计算，忽略叠层与标记。';
      el('leftInfo').hidden=false;
    }
    paint();
    if(turn!==generation) return;
    statusBox.textContent=label(row)+'，文件与调用已核对。';
    panel.hidden=false;
  } catch {
    if(turn===generation) erase('无法核对，请检查原副本、授权和本机地址，修复后重新读取。',true);
  } finally {
    decoded.forEach(x=>x.close());
    // 清空画面也会递增 generation，只有最后发起的读取可以解锁和恢复焦点。
    if(activeRead===turn) {
      activeRead=0;
      lock(false);
      if([slot,reference,el('retry'),el('find'),el('key')].includes(focused) &&
         document.activeElement===document.body && document.hasFocus()) {
        focused.focus({preventScroll:true});
      }
    }
  }
}
function findVersion() {
  const index=versions.findIndex(x=>x.version===el('key').value.trim());
  if(index<0) {
    erase('未找到完整版本号。',true);
    return;
  }
  if(slot.selectedIndex!==index) {
    slot.selectedIndex=index;
    choices();
  }
  show();
}
el('search').onsubmit=event=>{event.preventDefault();findVersion();};
slot.onchange=()=>{el('key').value='';choices();show();};
reference.onchange=()=>{el('key').value='';show();};
el('retry').onclick=()=>el('key').value.trim()?findVersion():show();
opacity.oninput=paint;
el('toggle').onclick=()=>{
  if(timeout()) return;
  const large=panel.classList.toggle('large');
  el('toggle').setAttribute('aria-pressed',String(large));
  el('toggle').textContent=large?'适应窗口':'放大两张图';
  focusPoint();
};
const crops=Array.from(document.querySelectorAll('.crop'));
for(const box of crops) box.onscroll=()=>{
  const other=crops.find(c=>c!==box);
  other.scrollTo(box.scrollLeft,box.scrollTop);
};
document.addEventListener('visibilitychange',timeout);
window.addEventListener('pagehide',()=>{activeRead=0;erase('请重新读取。');el('key').value='';lock(false);});
show(true);
