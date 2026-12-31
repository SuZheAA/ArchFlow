'use strict';
const $=id=>document.getElementById(id);
const axes=[
  ['mass','体量','屋面和墙角位置是否保留？',['保留','变化','无法判断']],
  ['frame','构图','检查取景、留白和遮挡。',['保留','变化','无法判断']],
  ['style','风格','对照色板，检查主色和明暗关系。',['接近','有偏差','无法判断']]
];
const rows=new Map(), notes=new Map(), urls=new Map();
const exact=(o,keys)=>o && typeof o==='object' && !Array.isArray(o) &&
  JSON.stringify(Object.keys(o).sort())===JSON.stringify([...keys].sort());
const canonical=x=>JSON.stringify(x,Object.keys(x).sort());
const sha=async bytes=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),
  n=>n.toString(16).padStart(2,'0')).join('');
const hash=value=>sha(new TextEncoder().encode(JSON.stringify(value)));
const empty=()=>axes.map(()=>['','']);
const selected=()=>rows.get($('view').value+'/'+$('palette').value);
const hex=s=>typeof s==='string' && /^[0-9a-f]{64}$/.test(s);
function requireOk(condition) { if(!condition) throw Error('mismatch'); }

async function verify() {
  const bundle=JSON.parse($('data').textContent);
  requireOk(Array.isArray(bundle.rows) && bundle.rows.length===8);
  const groups=new Map(), palettes=new Map();
  for(const {id,spec:s} of bundle.rows) {
    const k=s.case+'/'+s.palette;
    requireOk(!rows.has(k) && ['RH-P','RH-O','SU-P','SU-O'].includes(s.case) &&
      ['clay','tide'].includes(s.palette) && s.simulated===true && s.purpose==='R07b-palette-practice-v1' &&
      Number.isSafeInteger(s.attempt) && s.attempt>0 && [s.permit,s.configuration,s.normalized,s.original,
      s.camera,s.normalization,s.parent,s.swatch,s.output].every(hex) && s.parent!==s.output);
    requireOk(s.seed===42 && s.projection===(s.case.endsWith('-P')?'perspective':'orthographic'));
    requireOk(hex(id) && await sha(new TextEncoder().encode(canonical(s)))===id);
    requireOk(s.counts.length===8 && s.counts.every(x=>Number.isSafeInteger(x)&&x>=0) &&
      s.counts.reduce((a,b)=>a+b,0)<=1024*(1024-45));
    const [x,y,width]=s.crop;
    requireOk(s.crop.length===3 && s.crop.every(Number.isSafeInteger) && width>0 && x>=0 && y>=0 &&
      x+width<=1024 && y+width<=1024);
    const common=JSON.stringify([s.project,s.run,s.attempt,s.configuration,s.original,s.normalized,
      s.camera,s.normalization,s.view,s.seed,s.projection,s.parent,s.crop,s.counts]);
    const ref=JSON.stringify([s.project,s.reference,s.permit,s.swatch]);
    requireOk((!groups.has(s.case) || groups.get(s.case)===common) &&
      (!palettes.has(s.palette) || palettes.get(s.palette)===ref));
    groups.set(s.case,common);
    palettes.set(s.palette,ref);
    for(const key of ['parent','output','swatch']) {
      const h=s[key], size=key==='swatch'?'768x64':'1024x1024';
      if(!urls.has(h)) {
        const bytes=Uint8Array.from(atob(bundle.images[h]),c=>c.charCodeAt(0));
        requireOk(await sha(bytes)===h);
        const image=new Image();
        image.src='data:image/png;base64,'+bundle.images[h];
        await image.decode();
        urls.set(h,{src:image.src,size:image.naturalWidth+'x'+image.naturalHeight});
      }
      requireOk(urls.get(h).size===size);
    }
    rows.set(k,{id,spec:s});
    notes.set(id,empty());
  }
  requireOk(groups.size===4 && palettes.size===2 && new Set(palettes.values()).size===2);
}

function wipe() {
  const pct=Number($('mix').value);
  $('cover').style.clipPath='inset(0 0 0 '+pct+'%)';
  $('split').style.left=pct+'%';
  $('split').hidden=pct===0 || pct===100;
  $('left').hidden=pct<25;
  $('right').hidden=pct>65;
  $('mix').setAttribute('aria-valuetext','父图 '+pct+'%，校样 '+(100-pct)+'%');
}
function zoom() {
  const [x,y,w]=$('zoom').getAttribute('aria-pressed')==='true'?selected().spec.crop:[0,0,1024];
  for(const id of ['parent','proof']) Object.assign($(id).style,
    {width:102400/w+'%',left:-100*x/w+'%',top:-100*y/w+'%'});
}
function valid(fields) {
  return Array.isArray(fields) && fields.length===3 && fields.every((pair,i)=>
    Array.isArray(pair) && pair.length===2 && ['',...axes[i][3]].includes(pair[0]) &&
    typeof pair[1]==='string' && pair[1].length<=180 && !/[\u0000-\u0008\u000b-\u001f\u007f]/u.test(pair[1]));
}
let revision=0;
function update() {
  revision++;
  const values=axes.map(([k])=>[$(k).value,$(k+'Note').value]);
  notes.set(selected().id,values);
  $('count').textContent=values.filter(([choice,text])=>choice && text.trim()).length+' / 3 已记录';
  $('notice').textContent='';
}
function show() {
  const {id,spec:s}=selected();
  $('parent').src=urls.get(s.parent).src;
  $('proof').src=urls.get(s.output).src;
  $('swatch').src=urls.get(s.swatch).src;
  $('title').textContent=$('palette').selectedOptions[0].text+' · 参照色板';
  $('status').textContent=s.case+'　/　模拟任务 · 尝试 '+s.attempt;
  $('coverage').textContent='正面 '+s.counts[2].toLocaleString('zh-CN')+' 像素 · 侧窗 '+
    s.counts[5].toLocaleString('zh-CN')+' 像素'+(s.counts[5]===0?'（未匹配，不作判断）':'');
  $('trace').replaceChildren();
  for(const [label,v] of [['校样号',id],['任务',s.run],['视图',s.view],['种子',s.seed],['配置',s.configuration],['原图',s.original],
    ['归一图',s.normalized],['相机',s.camera],['归一参数',s.normalization],['父图',s.parent],['来源','本包程序自造八色参照'],
    ['参照号',s.reference],['用途',s.purpose],['登记摘要',s.permit],['参照',s.swatch],['校样',s.output],
    ['命中数',s.counts.join(' / ')]]) {
    const term=document.createElement('dt'), desc=document.createElement('dd');
    term.textContent=label;
    desc.textContent=v;
    $('trace').append(term,desc);
  }
  axes.forEach(([key],i)=>{
    [$(key).value,$(key+'Note').value]=notes.get(id)[i];
  });
  update();
  zoom();
  wipe();
}

function packet(row,fields) {
  return {format:'archflow-r07b-practice-1',id:row.id,case:row.spec.case,palette:row.spec.palette,
    parent:row.spec.parent,reference:row.spec.swatch,output:row.spec.output,axes:axes.map(a=>a[0]),fields};
}
async function save() {
  const row=selected();
  update();
  const data=packet(row,notes.get(row.id));
  if(!valid(data.fields)) { $('notice').textContent='请检查输入长度和控制字符。';return; }
  const json=JSON.stringify({data,sha256:await hash(data)});
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([json],{type:'application/json'}));
  a.download='R07b-'+row.spec.case+'-'+row.spec.palette+'-'+row.id.slice(0,10)+'.json';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),2000);
}
async function restore() {
  const file=$('load').files[0], row=selected(), start=++revision;
  $('load').value='';
  if(!file) return;
  const blank=()=>JSON.stringify(notes.get(row.id))===JSON.stringify(empty());
  try {
    requireOk(file.size<=16384 && blank());
    const raw=await file.text(), record=JSON.parse(raw);
    requireOk(exact(record,['data','sha256']) && raw===JSON.stringify(record));
    const data=record.data;
    requireOk(valid(data.fields) && JSON.stringify(data)===JSON.stringify(packet(row,data.fields)));
    requireOk(await hash(data)===record.sha256 && start===revision && row===selected() && blank());
    notes.set(row.id,data.fields);
    show();
    $('notice').textContent='已恢复本组记录。';
  } catch {
    if(start!==revision) return;
    $('notice').textContent='未导入。请确认文件完整、组别相符且本组为空。';
  }
}
async function init() {
  await verify();
  for(const [key,label,hint,options] of axes) {
    const group=document.createElement('fieldset'), head=document.createElement('div');
    head.className='head';
    const name=document.createElement('label'), select=document.createElement('select');
    name.textContent=label;
    name.htmlFor=select.id=key;
    select.add(new Option('未判断',''));
    for(const value of options) select.add(new Option(value,value));
    const text=document.createElement('textarea');
    text.placeholder=hint;
    text.id=key+'Note';
    text.rows=2;
    text.maxLength=180;
    text.setAttribute('aria-label',label+'依据');
    select.onchange=text.oninput=update;
    head.append(name,select);
    group.append(head,text);
    $('form').append(group);
  }
  $('mix').oninput=wipe;
  $('zoom').onclick=()=>{
    $('zoom').setAttribute('aria-pressed',String($('zoom').getAttribute('aria-pressed')!=='true'));
    zoom();
  };
  for(const [id,pct] of [['before',100],['half',50],['after',0]]) $(id).onclick=()=>{
    $('mix').value=String(pct);
    wipe();
  };
  $('save').onclick=save;
  $('load').onchange=restore;
  show();
  for(const id of ['view','palette']) {
    $(id).disabled=false;
    $(id).onchange=show;
  }
  $('content').hidden=false;
}
init().catch(()=>{$('status').textContent='无法核对离线图像或来源，请重新生成。';});
