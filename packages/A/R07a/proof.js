"use strict";
const $=id=>document.getElementById(id);
const {rows,images}=JSON.parse($("bundle").textContent);
const frame=$("frame").getContext("2d"), detail=$("detail").getContext("2d");
const choices=["view","face","finish"], sessions=new Map();
const schema="material-review-v1";
const buttons=[...document.querySelectorAll("[data-mode]")];
const tell=s=>{$("notice").textContent=s};
let current=null, mode="compare", zoom=true, busy=false, dirty=false;
const choose=()=>choices.map(id=>$(id).value);
const display=(n)=>n.toLocaleString("en-US");
const canonical=v=>v instanceof Array?v.map(canonical):
  (v && typeof v==="object"?Object.fromEntries(Object.keys(v).sort().map(k=>[k,canonical(v[k])])):v);
async function hash(bytes) {
  const raw=await crypto.subtle.digest("SHA-256",bytes);
  return Array.from(new Uint8Array(raw),v=>v.toString(16).padStart(2,"0")).join("");
}
async function decode(id) {
  const bytes=Uint8Array.from(atob(images[id]),c=>c.charCodeAt(0));
  if(await hash(bytes)!==id) throw Error("digest");
  const url=URL.createObjectURL(new Blob([bytes],{type:"image/png"}));
  try {
    const img=new Image();
    img.src=url;
    await img.decode();
    if(img.naturalWidth!==1024 || img.naturalHeight!==1024) throw Error("size");
    return img;
  } finally { URL.revokeObjectURL(url); }
}
function wipe() {
  current=null;
  frame.clearRect(0,0,1024,1024);
  detail.clearRect(0,0,52,52);
  for(const id of ["position","values","trace","region","progress","description","selected","inside","outside"]) $(id).textContent="";
  $("decision").value=$("reason").value="";
  $("items").replaceChildren();
  $("hint").hidden=$("entry").hidden=$("move").hidden=$("caption").hidden=true;
  $("viewer").disabled=$("review").disabled=$("exports").disabled=true;
}
function draw() {
  if(!current) return;
  const {parent,candidate,mask,changes}=current.pics;
  const [left,top,span]=viewport();
  const paint=img=>frame.drawImage(img,left,top,span,span,0,0,1024,1024);
  const compare=mode==="compare";
  $("zoom").textContent=zoom?"显示全图":"聚焦住宅";
  $("zoom").setAttribute("aria-pressed",String(zoom));
  $("move").hidden=!compare;
  $("caption").hidden=!compare;
  buttons.forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.mode===mode)));
  if(compare) {
    const x=Math.round(Number($("move").value)*10.24);
    paint(candidate);
    frame.save();
    frame.beginPath();frame.rect(0,0,x,1024);frame.clip();
    paint(parent);
    frame.restore();
    if(x>0 && x<1024) {
      frame.fillStyle="#143b3b";frame.fillRect(x-3,0,6,1024);
      frame.fillStyle="#fff";frame.fillRect(x-1,0,2,1024);
    }
  } else {
    paint(mode==="mask"?mask:mode==="changes"?changes:candidate);
    if(!zoom && mode==="changes" && current.area) {
      const [x,y,x2,y2]=current.area.box;
      frame.lineWidth=3;frame.strokeStyle="#ffcf55";
      frame.strokeRect(x-7,y-7,x2-x+14,y2-y+14);
    }
  }
}
function inspect(x,y) {
  if(!current) return;
  const {parent,candidate,mask}=current.pics;
  detail.clearRect(0,0,52,52);
  detail.drawImage(candidate,26-x,26-y);
  const pixel=img=>{
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=1;
    const ctx=canvas.getContext("2d");
    ctx.drawImage(img,-x,-y);
    return Array.from(ctx.getImageData(0,0,1,1).data).slice(0,3);
  };
  const a=pixel(parent), b=pixel(candidate);
  $("position").textContent="("+x+", "+y+") · "+(pixel(mask)[0]?"选区内":"选区外");
  $("values").textContent="RGB　"+a.join(", ")+" → "+b.join(", ");
  detail.lineWidth=1;detail.strokeStyle="#f35";
  detail.strokeRect(24.5,24.5,4,4);
}
function locked(value) {
  busy=value;
  $("inputs").disabled=value;
  $("review").disabled=value||!current;
  $("viewer").disabled=$("exports").disabled=value||!current;
}
function showRegion(id,focus=false) {
  const {row,events}=current, regions=row.summary.regions;
  const marks=new Map(events.map(e=>[e[0],e]));
  const r=regions.find(v=>v.id===id);
  current.area=r;
  $("entry").hidden=!r;
  $("progress").textContent=r?"已记录 "+marks.size+" / "+regions.length+" 区":"未检出区外变化";
  $("region").textContent=r?"区域 "+r.id+" · "+r.pixels+" 像素 · 八邻域连通":"可选择「越界练习」核对三处额外变化。";
  $("items").replaceChildren();
  for(const area of regions) {
    const option=document.createElement("button");
    option.textContent="第 "+area.id+" 区"+(marks.has(area.id)?" ✓":"");
    option.setAttribute("aria-pressed",String(r===area));
    option.onclick=()=>{
      if(dirty) return tell("请先记录或取消当前输入。");
      showRegion(area.id,true);
      $("items").children[area.id-1].focus();
    };
    $("items").append(option);
  }
  const last=marks.get(id);
  $("reason").value=last?.[2]??"";
  $("decision").value=last?.[1]??"";
  $("undo").disabled=$("save").disabled=!events.length;
  $("record").textContent=last?"修订并继续":"记录并继续";
  dirty=false;
  if(focus && r) { mode="changes";zoom=false; }
  inspect(...(r?.point??[512,512]));
  draw();
}
async function load() {
  if(busy) return;
  if(dirty) {
    choices.forEach((id,i)=>$(id).value=current.choice[i]);
    return tell("请先记录或取消当前输入。");
  }
  locked(true);wipe();tell("正在核对父图、选区和改版摘要…");
  try {
    const choice=choose();
    const row=rows.find(({source:s})=>[s.case,s.face,s.material].every((v,i)=>v===choice[i]));
    const {source,summary,hashes}=row;
    const proof=canonical({source,summary,hashes,schema:"material-proof-v1"});
    if(source.simulated!==true || await hash(new TextEncoder().encode(JSON.stringify(proof)))!==row.id) throw Error("binding");
    const pics={};
    await Promise.all(["parent","mask","candidate","changes"].map(async key=>{pics[key]=await decode(hashes[key]);}));
    if(!sessions.has(row.id)) sessions.set(row.id,[]);
    current={row,choice,pics,events:sessions.get(row.id)};
    for(const k of ["selected","inside","outside"]) $(k).textContent=display(summary[k]);
    $("hint").hidden=source.material!=="fault";
    $("hint").textContent="练习反例：额外改变了三处区外像素。黄色方框指示选中区域，未包含在像素计数中。";
    $("trace").textContent=["配置 "+source.configuration,"任务 "+source.task,"尝试 "+source.attempt,
      "标准图 "+source.standard,"父图 "+hashes.parent,"选区 "+hashes.mask,"改版 "+hashes.candidate,
      "差异 "+hashes.changes,"绑定 "+row.id].join("\n");
    $("description").style.borderColor=source.material==="oak"?"#b88b50":"#ab5135";
    $("description").textContent=source.material==="oak"?"浅橡木纹 · 竖向分缝，固定 16 像素间距":"暖红砖纹 · 交错铺排，砖格 28 × 12 像素";
    zoom=source.material!=="fault";
    mode=source.material==="fault"?"changes":"compare";
    showRegion(1);
    tell(current.events.length?"已恢复本页该视图的观察。":"图像与记录摘要已核对。");
  } catch {
    wipe();tell("未能核对图像或记录，请用支持本机摘要校验的浏览器打开原始练习页。");
  } finally {locked(false);}
}
function valid(entry) {
  return Array.isArray(entry) && entry.length===3 && Number.isSafeInteger(entry[0])
    && current.row.summary.regions.some(r=>r.id===entry[0])
    && ["疑似意外改动","边界混色","待辨认"].includes(entry[1])
    && typeof entry[2]==="string" && entry[2].trim().length && entry[2].length<=180
    && !/[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029]/u.test(entry[2]);
}
choices.forEach(id=>$(id).onchange=load);
function viewport(){return zoom?current.row.source.focus:[0,0,1024]}
buttons.forEach(b=>b.onclick=()=>{
  mode=b.dataset.mode;
  if(mode==="changes" && current.area) zoom=false;
  draw();
});
$("zoom").onclick=()=>{zoom=!zoom;draw()};
$("move").oninput=draw;
$("frame").onclick=e=>{
  const rect=$("frame").getBoundingClientRect();
  const [left,top,span]=viewport();
  const coord=f=>Math.max(0,Math.min(span-1,Math.floor(f*span)));
  inspect(left+coord((e.clientX-rect.left)/rect.width),top+coord((e.clientY-rect.top)/rect.height));
};
$("reason").oninput=$("decision").onchange=()=>{dirty=true};
$("discard").onclick=()=>{showRegion(current.area.id);tell("已取消当前输入。")};
$("record").onclick=()=>{
  const {events,area,row}=current;
  const entry=[area.id,$("decision").value,$("reason").value.trim()];
  if(!valid(entry)) return tell("请选择判断并填写不超过 180 字的单行依据。");
  if(!canFinish([...events,entry])) return tell("请保留完成剩余区域的次数，或先导出已有记录。");
  events.push(entry);
  const next=row.summary.regions.find(r=>!events.some(e=>e[0]===r.id));
  showRegion(next?.id??area.id,true);
  tell(next?"已记录并定位下一个区域。":"各区均有记录，请导出并独立复核。");
};
$("undo").onclick=()=>{
  if(dirty) return tell("请先取消当前输入。");
  const removed=current.events.pop();
  showRegion(removed[0],true);
  tell("已撤回上一条操作，本页保留此前记录。");
};
function canFinish(log) {
  return log.length+current.row.summary.regions.length-new Set(log.map(e=>e[0])).size<=512;
}
function download(blob,name) {
  const a=document.createElement("a");
  a.href=URL.createObjectURL(blob);
  a.download="material-"+current.row.id.slice(0,12)+"-"+name;
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
}
for(const btn of document.querySelectorAll("[data-save]")) btn.onclick=()=>{
  const key=btn.dataset.save;
  if(key==="summary") {
    download(new Blob([JSON.stringify(current.row,null,2)],{type:"application/json"}),"summary.json");
  } else {
    const raw=Uint8Array.from(atob(images[current.row.hashes[key]]),c=>c.charCodeAt(0));
    download(new Blob([raw],{type:"image/png"}),key+".png");
  }
  tell("已请求保存完整尺寸的校样材料。清单与观察记录分别导出。");
};
$("save").onclick=()=>{
  if(dirty) return tell("请先记录或取消当前输入。");
  const body=JSON.stringify([schema,current.row.id,current.events]);
  download(new Blob([body],{type:"application/json"}),"review.json");
  tell("已请求导出此视图、选区和材质的操作记录。请核对下载结果。");
};
$("restore").onchange=async e=>{
  const file=e.target.files[0];
  e.target.value="";
  if(!file || busy || !current) return;
  if(dirty || current.events.length) return tell("为保留本页输入，请在空白记录中恢复。");
  locked(true);
  try {
    if(file.size>1024*1024) throw Error("size");
    const data=JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer()));
    if(!Array.isArray(data)||data.length!==3||data[0]!==schema||data[1]!==current.row.id||
       !Array.isArray(data[2])||!data[2].length||data[2].length>512||!data[2].every(valid)||!canFinish(data[2])) throw Error("record");
    current.events.push(...data[2]);
    const next=current.row.summary.regions.find(r=>!current.events.some(event=>event[0]===r.id));
    showRegion(next?.id??1,true);
    tell("已恢复匹配的观察记录。内容与作者仍需独立核实。");
  } catch {tell("记录无效或与本次校样不匹配，未导入。")}
  finally {locked(false);}
};
load();
