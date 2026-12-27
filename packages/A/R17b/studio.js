const el=id=>document.getElementById(id);
const token=location.hash.slice(1), source=el('source'), seed=el('seed'), image=el('image');
const confirm=el('confirm'), open=el('open'), note=el('note');
let snapshot=null, busy=false;
const revision=el('revision'), parentSelect=el('parent'), reopen=el('reopen');
const parents=new Map();
let candidate=null;
// 仅在本标签页暂存因辅助预览中断的取舍。保留输入，不保留图像或提交许可。
let draft=null;
function rememberDraft() {
  if(!candidate) return;
  draft={candidate,source:source.value,snapshot,seed:seed.value,
    parent:parentSelect.selectedIndex<0 ? null : parentSelect.value,
    decision:el('decision').value,reason:el('reason').value,comment:el('comment').value};
}
function sameSource() {
  return draft && draft.source===source.value && draft.snapshot===snapshot;
}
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
  if(sameSource() && draft.seed===seed.value && !row.created &&
     ['configuration','run','attempt','slot'].every(k=>candidate[k]===draft.candidate[k])) {
    for(const id of ['decision','reason','comment']) el(id).value=draft[id];
    if(Array.from(parentSelect.options).some(item=>item.value===draft.parent))
      parentSelect.value=draft.parent;
    else
      parentSelect.selectedIndex=-1;
    el('approve').checked=false;
    note.textContent+=' · 已恢复未保存的输入，请重新核对父版和取舍。';
  }
  draft=null;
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
  const missing=parentSelect.selectedIndex<0;
  el('parentId').textContent=missing?'原父版未能恢复。请重新选择父版，或明确选择无父版新建分支。':
    parentSelect.value?'父版号 '+parentSelect.value:'';
  el('fields').disabled=busy || !candidate;
  el('save').disabled=missing || !valid || busy || !candidate || !el('approve').checked ||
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
const lengthPanel=el('lengthPanel'), lengthStatus=el('lengthStatus'), measure=el('measureLengths');
function clearLengths() {
  el('lengthRows').replaceChildren();
  lengthStatus.textContent='';
  el('lengthTable').hidden=true;
}
function renderLengths(data) {
  const labels=new Map(Object.entries({subject:'主体',site:'场地',view:'视图',camera:'相机',
    materials:'材质',light:'光照',weather:'天气',style:'风格',preserve:'保留项',height:'高度'}));
  if(data.stage!=='length_preview' || data.revision!=='462165984030d82259a11f4367a4eed129e94a7b' ||
     data.limit!==77 || JSON.stringify(data.tokenizers)!=='["tokenizer","tokenizer_2"]' ||
     data.negative!==null || !Array.isArray(data.prefixes)) throw Error('scope');
  // 当前校样不支持负提示，保留项和高度可省略。
  const keys=data.prefixes.map(r=>r.field);
  const expected=[...labels.keys()].filter(k=>!['height','preserve'].includes(k) || keys.includes(k));
  if(JSON.stringify(keys)!==JSON.stringify(expected)) throw Error('fields');
  const fragment=document.createDocumentFragment();
  for(const {field,counts} of data.prefixes) {
    if(!Array.isArray(counts) || counts.length!==2 ||
       !counts.every(n=>Number.isSafeInteger(n) && n>=2)) throw Error('counts');
    const row=document.createElement('tr'), label=document.createElement('th');
    label.scope='row';
    label.textContent=labels.get(field);
    row.append(label);
    for(const n of counts) {
      const cell=document.createElement('td');
      cell.textContent=n>77?n+' 超限':String(n);
      if(n>77) cell.className='excess';
      row.append(cell);
    }
    fragment.append(row);
  }
  const last=data.prefixes.at(-1);
  const over=data.prefixes.find(r=>r.counts.some(n=>n>77));
  const summary=last.counts.some(n=>n>77)?'全文超限，首次超限在'+labels.get(over.field)+'段。请精简后重新核对。':
    '全文在长度范围内，仅供核对。';
  el('lengthRows').replaceChildren(fragment);
  el('lengthTable').hidden=false;
  lengthStatus.textContent='第一套 '+last.counts[0]+'，第二套 '+last.counts[1]+'。'+summary;
}
measure.onclick=async ()=>{
  if(busy || !snapshot || lengthPanel.hidden) return;
  const index=Number(source.value), selected=snapshot;
  lock(true);
  clearLengths();
  lengthStatus.textContent='正在本机核对两套词表和模板…';
  try {
    const data=await (await api('lengths',{source:index,configuration:selected})).json();
    if(snapshot!==selected || Number(source.value)!==index) {clearLengths();return;}
    if(data.source!==index || data.configuration!==selected) throw Error('configuration');
    renderLengths(data.report);
  } catch {
    rememberDraft();
    clear();
    note.textContent='未能核对提示长度，请检查授权、模板与本机分词环境后重新核对。';
    if(draft) note.textContent+=' 本页已暂存取舍。重新核对后确认同一任务可恢复。';
  } finally {lock(false);}
};
const planPanel=el('planPanel'), planForm=el('planForm'), planStatus=el('planStatus');
let originalSeed=null;
async function inspectInputs() {
  if(busy || el('cpuPanel').hidden || el('planResult').hidden || planPanel.hidden ||
     !snapshot || seed.value!==originalSeed) return;
  clearInputs();
  const opts=planOptions();
  const input={source:Number(source.value),configuration:snapshot,seed:Number(originalSeed),
               ...opts,draft_sha256:el('planDigest').textContent};
  const request=el('planRequest').textContent;
  const status=el('cpuStatus');
  lock(true);
  status.textContent='正在本机复核词表、图像张量与时间步，请稍候…';
  try {
    const {record:r,source:index,configuration}=await (await api('sdxl-inputs',input)).json();
    // 本版回执为单层 ASCII 键，值仅含标记、整数、字符串和布尔值。
    const {receipt_sha256,...fields}=r;
    const canonical=JSON.stringify(fields,Object.keys(fields).sort());
    const actual=await checksum(new Blob([canonical]));
    if(input.configuration!==snapshot || input.source!==Number(source.value) ||
       seed.value!==originalSeed || input.draft_sha256!==el('planDigest').textContent ||
       JSON.stringify(opts)!==JSON.stringify(planOptions())) {
      clearPlan();
      return;
    }
    if(actual!==receipt_sha256 || index!==input.source || configuration!==snapshot ||
       r.stage!=='sdxl_inputs_verified' ||
       r.inference!==false || r.executable!==false || r.draft_sha256!==input.draft_sha256 ||
       r.request_sha256!==request || r.original_sha256!==el('sha').textContent ||
       r.seed!==input.seed || r.requested_steps!==(opts.steps??20) ||
       r.effective_steps!==Math.floor(opts.strength*r.requested_steps) ||
       r.classifier_free_guidance!==((opts.guidance_scale??5)>1) ||
       ![r.normalized_sha256,r.tensor_sha256,r.receipt_sha256,r.preprocessing_sha256]
         .every(s=>typeof s==='string' && /^[0-9a-f]{64}$/.test(s))) throw Error('receipt');
    status.textContent='CPU 输入已核对。1024 × 1024 像素，Euler 有效步数 '+
      r.effective_steps+' / '+r.requested_steps+'，无分类器引导'+
      (r.classifier_free_guidance?'开启':'关闭')+'。未加载权重，未生成图像。';
    el('cpuTensor').textContent=r.tensor_sha256;
    el('cpuDigest').textContent=r.receipt_sha256;
    el('cpuDetails').hidden=false;
  } catch {
    rememberDraft();
    clear();
    note.textContent='输入核对失败。请检查授权、登记版本和本机环境后重新核对。';
    if(draft) note.textContent+=' 本页已暂存取舍，确认同一任务后可恢复。';
  } finally {lock(false);}
}
el('checkInputs').onclick=inspectInputs;
function clearInputs() {
  clearControl();
  el('cpuDetails').hidden=true;
  el('checkControl').disabled=true;
  for(const id of ['cpuStatus','cpuTensor','cpuDigest']) el(id).textContent='';
}
function clearPlan() {
  priorControl='';
  clearInputs();
  el('savedPlan').value='';
  for(const id of ['planStatus','planSettings','planRequest','planDigest']) el(id).textContent='';
  el('planResult').hidden=true;
  if(!planPanel.hidden && seed.value!==originalSeed)
    planStatus.textContent='改种子会清空未保存的理由和评语，请先保存取舍，再恢复登记种子 '+originalSeed+' 后核对。';
}
function planOptions() {
  const opts={strength:el('strength').valueAsNumber};
  if(el('steps').value!=='') opts.steps=el('steps').valueAsNumber;
  if(el('draftGuidance').value!=='') opts.guidance_scale=el('draftGuidance').valueAsNumber;
  return opts;
}
function renderPlan(data, input, options) {
  if(data.source!==input.source || data.configuration!==input.configuration ||
     data.seed!==input.seed || data.original_sha256!==el('sha').textContent ||
     data.executable!==false || !data.options ||
     Object.keys(data.options).length!==Object.keys(options).length ||
     Object.keys(options).some(k=>data.options[k]!==options[k])) throw Error('binding');
  if(data.stage==='too_long') {
    planStatus.textContent='提示超过 77 个词元。请在上方核对提示长度，确认超限段后另拟版本。';
    return;
  }
  if(data.stage==='insufficient_steps') {
    planStatus.textContent='有效步数不足 1，请增大重绘强度或步数。';
    return;
  }
  const validHash=v=>typeof v==='string' && /^[0-9a-f]{64}$/.test(v);
  if(data.stage!=='sdxl_draft' || !validHash(data.draft_sha256) || !validHash(data.request_sha256) ||
     !Array.isArray(data.counts) || data.counts.length!==2 ||
     !data.counts.every(n=>Number.isInteger(n)&&n>=2&&n<=77) ||
     !Array.isArray(data.settings) || data.settings.length!==4) throw Error('response');
  const expected={seed:input.seed,steps:options.steps??20,strength:options.strength,
                  guidance_scale:options.guidance_scale??5};
  const labels=['种子','步数','重绘强度','引导系数'];
  const summary=Object.keys(expected).map((name,i)=>{
    const row=data.settings[i], implicit=!(name in input);
    if(row.name!==name || row.value!==expected[name] ||
       row.source!==(implicit?'default':'explicit')) throw Error('setting');
    return labels[i]+' '+row.value+(implicit?'（默认）':'');
  });
  el('planSettings').textContent=summary.join(' · ');
  el('planRequest').textContent=data.request_sha256;
  el('planDigest').textContent=data.draft_sha256;
  el('savedPlan').value=planRecord(input,data);
  el('planResult').hidden=false;
  planStatus.textContent='两套长度 '+data.counts.join(' / ')+'。草案已核对，未提交或生成。';
}
function planRecord(input,data) {
  return ['AFD1',input.configuration,input.seed,input.strength,input.steps??'-',input.guidance_scale??'-',
          data.request_sha256,data.draft_sha256].join('|');
}
let priorControl='';
function controlRecord(input,receipt) {
  return ['AFC1',input.low,input.high,input.input_receipt_sha256,input.edge_sha256,receipt,
          el('savedPlan').value].join('|');
}
function decodeControl(text) {
  if(text.length>640 || el('controlPanel').hidden) return;
  const [type,lo,hi,cpu,edge,pair,...rest]=text.split('|');
  const low=Number(lo),high=Number(hi);
  if(type!=='AFC1' || ![low,high].every(Number.isInteger) ||
     !(0<=low && low<high && high<=32767) || String(low)!==lo || String(high)!==hi ||
     ![cpu,edge,pair].every(s=>typeof s==='string' && /^[a-f0-9]{64}$/.test(s))) return;
  const plan=rest.join('|');
  if(decodeRecord(plan)) return {low,high,plan};
}
function decodeRecord(text) {
  if(text.length>384) return;
  const parts=text.split('|');
  if(parts.length!==8 || parts[0]!=='AFD1' || parts[1]!==snapshot || parts[2]!==originalSeed ||
     !parts.slice(6).every(x=>/^[a-f0-9]{64}$/.test(x))) return;
  const opts={strength:Number(parts[3])};
  if(!(opts.strength>0 && opts.strength<=1)) return;
  if(parts[4]!=='-') {
    opts.steps=Number(parts[4]);
    if(!Number.isInteger(opts.steps) || opts.steps<1 || opts.steps>100) return;
  }
  if(parts[5]!=='-') {
    opts.guidance_scale=Number(parts[5]);
    if(!(opts.guidance_scale>=0 && opts.guidance_scale<=20)) return;
  }
  const canonical=planRecord({configuration:snapshot,seed:originalSeed,...opts},
                             {request_sha256:parts[6],draft_sha256:parts[7]});
  if(canonical===text) return opts;
}
// 只重算当前配置的数值参数。粘贴内容不作为 API 请求或执行凭证。
planForm.oninput=event=>{
  if(event.target!==el('priorPlan')) el('priorPlan').value='';
  clearPlan();
};
planForm.onsubmit=event=>{event.preventDefault(); checkPlan(false);};
el('restorePlan').onclick=()=>checkPlan(true);
async function checkPlan(restoring) {
  if(busy || !snapshot || planPanel.hidden || seed.value!==originalSeed) return;
  clearPlan();
  const text=el('priorPlan').value.trim();
  const before=JSON.stringify(planOptions());
  const control=restoring && text.startsWith('AFC1|') ? decodeControl(text) : null;
  const plan=control?control.plan:text;
  const options=restoring ? decodeRecord(plan) : planOptions();
  if(!options) {
    planStatus.textContent='未恢复。请核对完整参数记录、视图、提示版本和登记种子。';
    return;
  }
  if(!(options.strength>0)) {
    planStatus.textContent='重绘强度须大于 0。';
    return;
  }
  const input={source:Number(source.value),configuration:snapshot,seed:Number(originalSeed),...options};
  lock(true);
  planStatus.textContent='正在复核本机来源、模板和词表…';
  try {
    const data=await (await api('sdxl-draft',input)).json();
    if(input.configuration!==snapshot || input.source!==Number(source.value) ||
       seed.value!==originalSeed || before!==JSON.stringify(planOptions()) ||
       (restoring && text!==el('priorPlan').value.trim())) {
      clearPlan();
      return;
    }
    if(restoring && (data.stage!=='sdxl_draft' || planRecord(input,data)!==plan)) {
      planStatus.textContent='未恢复。重新核对的草案与记录不一致，请确认版本和参数。';
      return;
    }
    renderPlan(data,input,options);
    el('priorPlan').value='';
    if(restoring) {
      el('strength').value=String(options.strength);
      el('steps').value=options.steps??'';
      el('draftGuidance').value=options.guidance_scale??'';
      planStatus.textContent+=' 已恢复参数。';
      if(control) {
        clearEdges();
        el('edgeLow').value=String(control.low);
        el('edgeHigh').value=String(control.high);
        priorControl=text;
        planStatus.textContent+=' 已填入边缘阈值。请重新核对 CPU 输入、计算边缘，再核对边缘输入以比较两次回执。';
      }
    }
  } catch {
    rememberDraft();
    clear();
    note.textContent='草案核对失败。请检查原件授权、配置与本机分词环境后重新核对。';
    if(draft) note.textContent+=' 本页已暂存取舍，确认同一任务后可恢复。';
  } finally {lock(false);}
}
const edgeImage=el('edgeImage'), edgeForm=el('edges'), edgeStatus=el('edgeStatus');
let seenEdges=null;
function clearControl() {
  el('savedControl').value='';
  el('controlStatus').textContent=el('controlTensor').textContent=el('controlDigest').textContent='';
  el('controlDetails').hidden=true;
}
function controlInput() {
  if(!snapshot || !seenEdges || el('controlPanel').hidden || el('cpuDetails').hidden ||
     el('edgeResult').hidden || el('planResult').hidden || seed.value!==originalSeed ||
     seenEdges.low!==el('edgeLow').valueAsNumber || seenEdges.high!==el('edgeHigh').valueAsNumber ||
     seenEdges.hash!==el('edgeHash').textContent || !seenEdges.pixels) return null;
  return {source:Number(source.value),configuration:snapshot,seed:Number(originalSeed),...planOptions(),
          draft_sha256:el('planDigest').textContent,input_receipt_sha256:el('cpuDigest').textContent,
          low:seenEdges.low,high:seenEdges.high,edge_sha256:seenEdges.hash};
}
el('checkControl').onclick=async()=>{
  const input=controlInput();
  if(busy || !input) return;
  clearControl();
  lock(true);
  el('controlStatus').textContent='正在核对来源、原图与条件张量…';
  try {
    const {record:r,source:index,configuration}=await (await api('sdxl-canny',input)).json();
    const {receipt_sha256,...fields}=r;
    const actual=await checksum(new Blob([JSON.stringify(fields,Object.keys(fields).sort())]));
    if(JSON.stringify(controlInput())!==JSON.stringify(input)) {clearControl();return;}
    if(index!==input.source || configuration!==input.configuration || receipt_sha256!==actual ||
       r.stage!=='sdxl_canny_verified' || r.executable!==false || r.inference!==false ||
       !['draft_sha256','input_receipt_sha256','low','high','edge_sha256'].every(k=>r[k]===input[k]) ||
       r.edge_pixels!==seenEdges.pixels || r.classifier_free_guidance!==((input.guidance_scale??5)>1) ||
       ![r.tensor_sha256,r.control_receipt_sha256,r.extraction_sha256].every(
          s=>typeof s==='string' && /^[0-9a-f]{64}$/.test(s))) throw Error('control');
    el('controlStatus').textContent='边缘输入已核对。阈值 '+r.low+' / '+r.high+'，'+
      r.edge_pixels.toLocaleString('zh-CN')+' 个边缘像素。未执行条件生成。';
    const saved=controlRecord(input,r.receipt_sha256);
    if(priorControl && priorControl!==saved) {
      el('controlStatus').textContent='与旧记录不一致，未恢复。请核对阈值、来源与环境。要另存新记录，请先重新核对草案。';
      return;
    }
    if(priorControl) el('controlStatus').textContent+=' 与旧记录逐项一致。';
    el('savedControl').value=saved;
    el('controlTensor').textContent=r.tensor_sha256;
    el('controlDigest').textContent=r.receipt_sha256;
    el('controlDetails').hidden=false;
  } catch {
    rememberDraft();
    clear();
    note.textContent='条件输入核对失败。请检查授权、版本和本机配置后重新核对。';
    if(draft) note.textContent+=' 本页已暂存取舍，确认同一任务后可恢复。';
  } finally {lock(false);}
};
function clearEdges() {
  clearControl();
  seenEdges=null;
  el('checkControl').disabled=true;
  el('edgeResult').hidden=true;
  el('edgeProof').open=false;
  el('edgeHash').textContent=el('edgeLabel').textContent=edgeStatus.textContent='';
  if(edgeImage.hasAttribute('src')) URL.revokeObjectURL(edgeImage.src);
  edgeImage.removeAttribute('src');
  el('edgeFrame').classList.remove('large');
  el('edgeZoom').setAttribute('aria-pressed','false');
  el('edgeZoom').textContent='放大查看';
}
el('edgeZoom').onclick=()=>{
  const large=el('edgeFrame').classList.toggle('large');
  el('edgeZoom').setAttribute('aria-pressed',String(large));
  el('edgeZoom').textContent=large?'适应窗口':'放大查看';
};
edgeForm.oninput=clearEdges;
edgeForm.onsubmit=async event=>{
  event.preventDefault();
  if(busy || !snapshot) return;
  clearEdges();
  const low=el('edgeLow').valueAsNumber, high=el('edgeHigh').valueAsNumber;
  if(!(low<high)) {
    edgeStatus.textContent='请将低阈值设为小于高阈值的整数。';
    return;
  }
  const mode=el('edgeMode').value, index=Number(source.value), selected=snapshot;
  const matches=()=>snapshot===selected && Number(source.value)===index &&
    low===el('edgeLow').valueAsNumber && high===el('edgeHigh').valueAsNumber && mode===el('edgeMode').value;
  lock(true);
  edgeStatus.textContent='正在核对授权并重算边缘…';
  try {
    const r=await api('edges',{source:index,configuration:selected,low,high,mode});
    const blob=await r.blob();
    const raw=r.headers.get('x-edge-sha256');
    const pixels=r.headers.get('x-edge-pixels');
    const sum=await checksum(blob);
    if(!/^(0|[1-9]\d*)$/.test(pixels??'') ||
       r.headers.get('x-edge-request')!==[selected,low,high,mode].join(':') ||
       blob.type!=='image/png' || !/^[0-9a-f]{64}$/.test(raw??'') ||
       r.headers.get('x-image-sha256')!==sum || (mode==='edges' && raw!==sum))
      throw Error('edge');
    if(!matches()) return;
    edgeImage.src=URL.createObjectURL(blob);
    await edgeImage.decode();
    if(!matches()) {clearEdges();return;}
    if(Number(pixels)>edgeImage.naturalWidth*edgeImage.naturalHeight) throw Error('count');
    seenEdges={low,high,hash:raw,pixels:Number(pixels)};
    el('edgeHash').textContent=raw;
    el('edgeLabel').textContent=el('host').textContent+' · '+low+' / '+high+' · '+
      el('edgeMode').selectedOptions[0].textContent;
    el('edgeResult').hidden=false;
    edgeStatus.textContent=pixels==='0'?'未检测到边缘，可降低阈值再试。':
      '检测到 '+Number(pixels).toLocaleString('zh-CN')+' 个边缘像素。仅供查看。';
  } catch {
    rememberDraft();
    clear();
    edgeStatus.textContent='未能核验边缘图。请重新核对授权、源图与配置。';
    if(draft) edgeStatus.textContent+=' 已在本页暂存取舍。点「重新核对」后确认同一任务可恢复。切换视图、改种子或离开本页会丢弃草稿。';
    note.textContent=edgeStatus.textContent;
  } finally {lock(false);}
};
async function checksum(blob) {
  const sum=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer());
  return Array.from(new Uint8Array(sum),b=>b.toString(16).padStart(2,'0')).join('');
}
function lock(on) {
  busy=on;
  el('edgeInputs').disabled=on || !snapshot;
  el('planInputs').disabled=on || !snapshot || planPanel.hidden || seed.value!==originalSeed;
  el('restoreInputs').disabled=el('planInputs').disabled;
  el('checkInputs').disabled=el('planInputs').disabled;
  el('checkControl').disabled=on || !controlInput();
  measure.disabled=on || !snapshot || lengthPanel.hidden;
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
  el('controlPanel').hidden=true;
  planPanel.hidden=true;
  planPanel.open=false;
  originalSeed=null;
  planForm.reset();
  clearPlan();
  lengthPanel.hidden=true;
  lengthPanel.open=false;
  clearLengths();
  clearEdges();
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
      const menu=await (await api('sources?menu=true')).json();
      if(Array.isArray(menu)) {
        for(const item of menu) {
          const label='视图 '+(item.view+1)+' · 提示 v'+item.version;
          const option=new Option(label,String(item.index));
          option.dataset.configuration=item.configuration;
          option.dataset.version=String(item.version);
          source.add(option);
        }
      } else {
        for(let i=0;i<menu;i++) source.add(new Option('视图 '+(i+1),String(i)));
      }
    }
    const query='?index='+source.value;
    const data=await (await api('source'+query)).json();
    const option=source.selectedOptions[0].dataset;
    if(option.configuration!==undefined &&
        (data.configuration!==option.configuration || String(data.version)!==option.version))
      throw Error('configuration');
    const blob=await (await api('image'+query)).blob();
    if(await checksum(blob)!==data.sha256)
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
    lengthPanel.hidden=data.length_preview!==true;
    originalSeed=seed.value;
    planPanel.hidden=lengthPanel.hidden || data.draft_preview!==true;
    el('cpuPanel').hidden=planPanel.hidden || data.input_preview!==true;
    el('controlPanel').hidden=el('cpuPanel').hidden || data.canny_preview!==true;
    for(const item of data.parents??[]) {
      const label='已核对历史版 · 种子 '+item.seed+' · '+item.version.slice(0,12);
      parents.set(item.version,{source:snapshot,label});
    }
    note.textContent='已核对原图和登记摘要。';
    if(sameSource()) {
      seed.value=draft.seed;
      clearPlan();
      note.textContent+=' 已保留原种子，请确认同一任务后核对暂存取舍。';
    }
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
source.onchange=()=>{draft=null;refresh();};
el('reload').onclick=refresh;
seed.oninput=()=>{draft=null;reset();el('priorPlan').value='';clearPlan();lock(busy);};
confirm.onchange=()=>lock(busy);
window.addEventListener('pagehide',()=>{draft=null;parents.clear();clear();});
window.addEventListener('pageshow',e=>{if(e.persisted) refresh();});
refresh();
