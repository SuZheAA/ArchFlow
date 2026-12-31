"use strict";
const $=id=>document.getElementById(id);
const {rows,images}=JSON.parse($("bundle").textContent);
const sides=["A","B"], views=[$("left"),$("right")];
const sessions=new Map(), schema="light-observations-v1";
const notice=message=>{$("status").textContent=message};
const kinds=["阴影冲突","生成伪影","待辨认"];
const clamp=(x,lo,hi)=>Math.min(hi,Math.max(lo,x));
let active=null, busy=false, dirty=false, lines=true, mode="pair";
let x=512,y=512;
const sorted=value=>Array.isArray(value)?value.map(sorted):
  value && typeof value==="object"?Object.fromEntries(Object.keys(value).sort().map(k=>[k,sorted(value[k])])):value;
async function hash(raw) {
  const buffer=await crypto.subtle.digest("SHA-256",raw);
  return Array.from(new Uint8Array(buffer),a=>a.toString(16).padStart(2,"0")).join("");
}
async function decode(id) {
  const bytes=Uint8Array.from(atob(images[id]),c=>c.charCodeAt(0));
  if(await hash(bytes)!==id) throw Error("digest");
  const url=URL.createObjectURL(new Blob([bytes],{type:"image/png"}));
  try {
    const img=new Image();
    img.src=url;
    await img.decode();
    if(img.naturalWidth!==1024 || img.naturalHeight!==1024) throw Error("shape");
    const canvas=document.createElement("canvas");
    canvas.width=canvas.height=1024;
    const ctx=canvas.getContext("2d");
    ctx.drawImage(img,0,0);
    return {canvas,pixels:ctx.getImageData(0,0,1024,1024).data,bytes};
  } finally {URL.revokeObjectURL(url)}
}
function verify(pics,expected) {
  const a=pics.maskA.pixels,b=pics.maskB.pixels;
  let A=0,B=0,common=0;
  const spots=[[],[]];
  for(let i=0;i<a.length;i+=4) {
    if(a[i]) A++;
    if(b[i]) B++;
    if(a[i] && b[i]) common++;
    if(a[i]!==b[i]) spots[a[i]?0:1].push(i/4);
  }
  if(A!==expected.A || B!==expected.B || common!==expected.common ||
      (!spots[0].length && !spots[1].length) || A+B-2*common!==expected.disagreement) throw Error("counts");
  return spots.filter(s=>s.length);
}
function viewport() {
  const z=Number($("zoom").value);
  if(z===0) return [0,0,1024];
  const [l,t,size]=active.row.spec.focus;
  if(z===1) return [l,t,size];
  const span=Math.round(size/z);
  return [clamp(x-Math.floor(span/2),0,1024-span),clamp(y-Math.floor(span/2),0,1024-span),span];
}
function layout(canvas) {
  const rect=canvas.getBoundingClientRect();
  const span=Math.min(rect.width,rect.height);
  return {rect,span,left:(rect.width-span)/2,top:(rect.height-span)/2};
}
function draw() {
  if(!active) return;
  const {pics,row}=active;
  const [l,t,size]=viewport();
  const offset=(y*1024+x)*4;
  document.querySelectorAll("[data-mode]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.mode===mode)));
  $("toggle").textContent=lines?"隐藏标线":"显示标线";
  $("toggle").setAttribute("aria-pressed",String(lines));
  $("point").textContent="("+x+", "+y+")　"+({pair:"校样",ground:"预期投影",parent:"共同父图"})[mode];
  $("context").textContent="两组预期投影相差 "+row.spec.expected.disagreement.toLocaleString("en-US")+" 像素";
  views.forEach((canvas,i)=>{
    const side=sides[i], image=pics[canvas.id], mask=pics["mask"+side];
    const selected=mode==="pair"?image:mode==="ground"?mask:pics.parent;
    const {rect,span,left,top}=layout(canvas);
    const ratio=Math.min(devicePixelRatio||1,2);
    canvas.width=Math.round(rect.width*ratio);
    canvas.height=Math.round(rect.height*ratio);
    const ctx=canvas.getContext("2d");
    ctx.scale(ratio,ratio);
    ctx.imageSmoothingEnabled=size>span;
    ctx.drawImage(selected.canvas,l,t,size,size,left,top,span,span);
    if(lines) {
      const u=left+(x+.5-l)*span/size, v=top+(y+.5-t)*span/size;
      ctx.save();
      ctx.beginPath();ctx.rect(left,top,span,span);ctx.clip();
      for(const [color,width] of [["#fff",3],["#a9244b",1]]) {
        ctx.strokeStyle=color;ctx.lineWidth=width;
        ctx.beginPath();ctx.arc(u,v,7,0,Math.PI*2);ctx.stroke();
        ctx.beginPath();
        ctx.moveTo(u-16,v);ctx.lineTo(u-6,v);ctx.moveTo(u+6,v);ctx.lineTo(u+16,v);
        ctx.moveTo(u,v-16);ctx.lineTo(u,v-6);ctx.moveTo(u,v+6);ctx.lineTo(u,v+16);ctx.stroke();
      }
      ctx.restore();
    }
    $("dir"+side).textContent="朝向光源　"+row.spec.lights[side].direction.join(", ");
    $("count"+side).textContent="预期受影 "+row.spec.expected[side].toLocaleString("en-US")+" 像素";
    $("rgb"+side).textContent=(mask.pixels[offset]?"投影内":"投影外")+" · RGB "+image.pixels.slice(offset,offset+3).join(", ");
  });
}
function lock(flag) {
  busy=flag;
  $("inputs").disabled=flag;
  for(const id of ["viewer","editor","notes","exports"]) $(id).disabled=flag||!active;
}
function clean() {
  $("why").value=$("category").value="";
  dirty=false;
}
function blocked() {
  if(!active || busy) return true;
  if(dirty) {notice("请先记录或取消当前输入，再移动或切换。");return true}
  return false;
}
function locate(u,v,side) {
  x=clamp(u,0,1023);y=clamp(v,0,1023);
  $("side").value=side;
  const [l,t,size]=viewport();
  if(x<l || y<t || x>=l+size || y>=t+size) $("zoom").value="0";
  draw();
}
function list() {
  const log=active.events;
  $("total").textContent="本组记录 · "+log.length;
  $("marks").replaceChildren();
  if(!log.length) $("marks").textContent="尚无记录。内容只保留在本页。";
  $("save").disabled=$("undo").disabled=!log.length;
  log.forEach(([side,u,v,kind,reason],index)=>{
    const b=document.createElement("button");
    b.textContent=(index+1)+"　"+side+" ("+u+", "+v+")　"+kind+" · "+reason;
    b.onclick=()=>{
      if(blocked()) return;
      mode="pair";lines=true;$("zoom").value="4";
      locate(u,v,side);
      views[sides.indexOf(side)].focus();
    };
    $("marks").append(b);
  });
}
function reset() {
  active=null;clean();
  for(const canvas of views) canvas.width=canvas.width;
  for(const id of ["dirA","dirB","point","context","countA","countB","rgbA","rgbB","trace","marks"]) $(id).textContent="";
  $("total").textContent="本组记录";
  $("notice").hidden=true;
}
async function load() {
  if(busy) return;
  if(dirty) {
    $("view").value=active.row.spec.source.case;
    $("exercise").value=active.row.spec.example;
    return notice("请先记录或取消当前输入，再切换组别。");
  }
  lock(true);reset();notice("正在核对来源和图像…");
  try {
    const row=rows.find(a=>a.spec.source.case===$("view").value && a.spec.example===$("exercise").value);
    const {spec,id}=row, {source:s,hashes}=spec;
    const bytes=new TextEncoder().encode(JSON.stringify(sorted(spec)));
    if(spec.schema!=="light-pair-v1" || s.simulated!==true || await hash(bytes)!==id) throw Error("binding");
    const pics={};
    await Promise.all(["left","right","maskA","maskB","parent"].map(async k=>{pics[k]=await decode(hashes[k])}));
    const spots=verify(pics,spec.expected);
    if(!sessions.has(id)) sessions.set(id,[]);
    active={row,pics,events:sessions.get(id),spots,step:0};
    $("notice").hidden=spec.example!=="exercise";
    $("trace").textContent=["配置 "+s.configuration,"任务 "+s.task,"尝试 "+s.attempt,
      "父图 "+hashes.parent,"A "+hashes.left,"B "+hashes.right,"绑定 "+id].join("\n");
    mode="pair";lines=true;
    $("zoom").value="1";
    const [l,t,span]=spec.focus;
    locate(l+Math.floor(span/2),t+Math.floor(span/2),"A");list();
    notice("来源、图像与预期投影计数已核对。");
  } catch {
    reset();notice("核对失败，已停用观察与导出。请用支持本机摘要校验的浏览器打开原始文件。");
  } finally {lock(false)}
}
$("view").onchange=$("exercise").onchange=load;
views.forEach((canvas,i)=>{
  canvas.onclick=e=>{
    if(blocked()) return;
    const {rect,span,left,top}=layout(canvas);
    const u=e.clientX-rect.left-left, v=e.clientY-rect.top-top;
    if(u<0 || v<0 || u>=span || v>=span) return;
    const [l,t,size]=viewport();
    locate(l+Math.floor(u*size/span),t+Math.floor(v*size/span),sides[i]);
  };
  canvas.onkeydown=e=>{
    const delta={ArrowRight:[1,0],ArrowLeft:[-1,0],ArrowUp:[0,-1],ArrowDown:[0,1]}[e.key];
    if(!delta) return;
    e.preventDefault();
    if(blocked()) return;
    const step=e.shiftKey?10:1;
    locate(x+step*delta[0],y+step*delta[1],sides[i]);
  };
});
new ResizeObserver(draw).observe(views[0]);
document.querySelectorAll("[data-mode]").forEach(b=>b.onclick=()=>{mode=b.dataset.mode;draw()});
$("zoom").onchange=()=>{
  if(!active) return;
  const [l,t,size]=viewport();
  if(x<l || y<t || x>=l+size || y>=t+size) {
    if(dirty) {$("zoom").value="0";notice("当前位置在取景框外，请先完成记录。")}
    else {x=l+Math.floor(size/2);y=t+Math.floor(size/2)}
  }
  draw();
};
$("toggle").onclick=()=>{lines=!lines;draw()};
$("spot").onclick=()=>{
  if(blocked()) return;
  const step=active.step++, sets=active.spots;
  const a=sets[step%sets.length];
  const p=a[Math.floor(a.length*[.5,.25,.75,.1,.9][Math.floor(step/sets.length)%5])];
  $("zoom").value="4";lines=true;
  locate(p%1024,Math.floor(p/1024),"B");
};
$("artifact").onclick=()=>{
  if(blocked() || active.row.spec.example!=="exercise") return;
  $("zoom").value="4";mode="pair";lines=true;
  locate(...active.row.spec.artifact,"B");
};
function valid(entry) {
  if(!Array.isArray(entry) || entry.length!==5) return false;
  const [side,u,v,kind,reason]=entry;
  return sides.includes(side) && [u,v].every(a=>Number.isInteger(a)&&a>=0&&a<1024)
    && kinds.includes(kind) && typeof reason==="string" && reason.trim().length && reason.length<=180
    && !/[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029]/u.test(reason);
}
$("category").onchange=$("why").oninput=()=>{dirty=true};
$("clear").onclick=()=>{clean();notice("已取消当前输入。")};
$("add").onclick=()=>{
  if(mode!=="pair") return notice("请先切回并列对照，确认位置后再记录。");
  const mark=[$("side").value,x,y,$("category").value,$("why").value.trim()];
  if(!valid(mark)) return notice("请选择现象，填写不超过 180 字的单行依据。");
  if(active.events.length>=256) return notice("本组最多 256 项，请先导出。");
  active.events.push(mark);clean();list();notice("已在本组记录该位置，点击记录可回看。");
};
$("undo").onclick=()=>{
  if(blocked()) return;
  const [side,u,v]=active.events.pop();
  mode="pair";lines=true;locate(u,v,side);
  list();notice("已撤回本组最后一项。");
};
function save(data,filename,type="application/json") {
  const a=document.createElement("a");
  a.download="light-"+active.row.id.slice(0,12)+"-"+filename;
  a.href=URL.createObjectURL(new Blob([data],{type}));
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  notice("已请求导出，请核对下载结果。");
}
$("save").onclick=()=>{
  if(!blocked()) save(JSON.stringify([schema,active.row.id,active.events]),"notes.json");
};
$("restore").onchange=async e=>{
  const file=e.target.files[0];
  e.target.value="";
  if(!file || blocked()) return;
  if(active.events.length) return notice("请在空白记录中恢复，已有记录不会被覆盖。");
  lock(true);
  try {
    if(file.size>1024*1024) throw Error("size");
    const data=JSON.parse(new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer()));
    if(!Array.isArray(data) || data.length!==3 || data[0]!==schema || data[1]!==active.row.id ||
       !Array.isArray(data[2]) || !data[2].length || data[2].length>256 || !data[2].every(valid)) throw Error("match");
    active.events.push(...data[2]);list();notice("已恢复本组记录。内容与作者仍需独立核实。");
  } catch {notice("文件无效或与本组不匹配，未导入。")}
  finally {lock(false)}
};
document.querySelectorAll("[data-file]").forEach(b=>b.onclick=()=>{
  const key=b.dataset.file;
  if(key==="manifest") save(JSON.stringify(active.row,null,2),"manifest.json");
  else save(active.pics[key].bytes,key+".png","image/png");
});
load();
