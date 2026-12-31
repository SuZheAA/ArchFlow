const el=id=>document.getElementById(id);
const token=location.hash.slice(1), source=el('source'), seed=el('seed'), image=el('image');
const confirm=el('confirm'), open=el('open'), note=el('note');
let snapshot=null, busy=false;
const revision=el('revision'), parentSelect=el('parent'), reopen=el('reopen');
const parents=new Map();
let candidate=null;
// 只保留公开给本机操作者的登记号。定位行不含会话令牌、理由或评语。
let lookupProject=null, locating=null;
function projectId(value) {
  return typeof value==='string' && /^prj_[0-9a-z]{8,32}$/.test(value);
}
const locatePanel=el('locatePanel'), locateForm=el('locateForm');
const locateStatus=el('locateStatus'), located=el('located'), stopLocate=el('stopLocate');
function clearLocated() {
  located.removeAttribute('href');
  located.hidden=true;
  locateStatus.textContent='';
}
function resetLocate() {
  clearLocated();
  locateForm.reset();
  locatePanel.open=false;
  locatePanel.hidden=true;
}
function updateRecord() {
  const valid=lookupProject && candidate && parentSelect.selectedIndex>=0;
  el('recordPanel').hidden=!valid;
  el('recordCode').value=valid?
    ['AFV1',lookupProject,snapshot,candidate.configuration,candidate.run,candidate.attempt,
      parentSelect.value || '-'].join('|'):'';
}
function lookupInput() {
  const parts=el('locateCode').value.trim().split('|');
  const [format,project,base,configuration,run,number,parent]=parts;
  const digest=value=>/^[0-9a-f]{64}$/.test(value);
  if(parts.length!==7 || format!=='AFV1' || project!==lookupProject || base!==snapshot ||
     !digest(configuration) || !/^run_[0-9a-f]{24}$/.test(run) ||
     !/^[1-9]\d*$/.test(number) || !Number.isSafeInteger(Number(number)) ||
     (parent!=='-' && !digest(parent))) return null;
  return {project_id:project,configuration,run_id:run,attempt_no:Number(number),
    parent:parent==='-'?null:parent,decision:el('locateDecision').value,
    reason:el('locateReason').value,comment:el('locateComment').value};
}
// 同一张原图可用于不同视图。任务只核对视图，版本面板还要核对提示版本。
// 同一任务和尝试号仍须指向原来的结果。迟到计数变化不改变胜出记录。
function validHistory(rows,attempt,status) {
  return Number.isSafeInteger(attempt) && attempt>0 && Array.isArray(rows) &&
    rows.length===attempt && rows.every((row,i)=>row?.number===i+1 &&
      row.status===(i+1===attempt?status:'failed') &&
      Number.isSafeInteger(row.late) && row.late>=0 &&
      (row.status!=='running' || row.late===0));
}
function successful(panel,attempt) {
  return validHistory(panel.attempts,attempt,'succeeded') &&
    panel.selected===attempt && panel.effective===attempt && panel.retryable===false &&
    Number.isSafeInteger(panel.output?.width) && panel.output.width>0 &&
    Number.isSafeInteger(panel.output?.height) && panel.output.height>0 &&
    typeof panel.output_sha256==='string' && /^[0-9a-f]{64}$/.test(panel.output_sha256);
}
function resultKey(panel) {
  // 在成功状态校验后调用。绑定像素尺寸，拒绝同一摘要对应两种尺寸。
  return [panel.output_sha256,panel.output.width,panel.output.height].join(':');
}
function sameView(panel,sourceData) {
  return panel.host===sourceData.host && panel.projection===sourceData.projection;
}
function sameVersionView(panel,sourceData) {
  return sameView(panel,sourceData) && panel.brief_version===sourceData.version;
}
stopLocate.onclick=()=>locating?.abort();
locateForm.oninput=clearLocated;
locateForm.onsubmit=async event=>{
  event.preventDefault();
  if(busy || !lookupProject || !sourceStamp || candidate || locatePanel.hidden) return;
  clearLocated();
  const input=lookupInput();
  if(!input) {
    locateStatus.textContent='请核对定位行、当前视图与提示版本。';
    return;
  }
  const index=source.value, stamp=sourceStamp;
  const controller=new AbortController();
  locating=controller;
  const {signal}=controller;
  const {wait,readSource,readRecord,timer,timedOut,validUntil}=previewWindow(controller,()=>locating===controller);
  lock(true);
  stopLocate.hidden=false;
  locateStatus.textContent='正在只读核对版本和原始登记…';
  try {
    const current=await readSource('?index='+index);
    if(sourceRecord(current)!==stamp || source.value!==index || sourceStamp!==stamp)
      throw Error('source');
    const response=await wait(api('locate/'+index,input,signal));
    const {data,expiry}=await readRecord(response,'X-Receipt-Expires-Ms');
    if(data.project!==input.project_id || data.simulated!==true ||
       typeof data.version!=='string' || !/^[a-f0-9]{64}$/.test(data.version) ||
       !Number.isSafeInteger(data.slot) || data.slot<0 ||
       response.headers.get('X-Receipt-Project')!=='active') throw Error('version');
    // 第二次只读版本槽位，不重复发送取舍文字。
    const state=await wait(readPanel(data.slot,signal));
    if(!sameVersionView(state,current.data) ||
       state.version!==data.version || state.run!==input.run_id ||
       !successful(state,input.attempt_no) ||
       state.decision!==input.decision || state.original_sha256!==current.data.sha256 ||
       state.archived!==false || state.simulated!==true ||
       !validUntil(expiry) || !validUntil(current.expiry) || sourceStamp!==stamp ||
       source.value!==index || sourceRecord(lookupInput())!==sourceRecord(input)) throw Error('changed');
    locateForm.reset();
    locateStatus.textContent='已找到相同取舍 · 版本 '+data.version+'。相同操作无法区分是哪一次写入。';
    located.href='/?slot='+data.slot+'#'+token;
    located.hidden=false;
    located.focus();
  } catch {
    if(locating!==controller) return;
    parents.clear();
    clear();
    note.textContent=(expiryNote(signal) || (timedOut()?'查找超时。':signal.aborted?'已停止查找。':'未能核实原取舍。'))+
      '本次查询没有提交任务或保存版本。请重新核对来源、授权与原记录，勿重复保存。';
  } finally {
    clearTimeout(timer);
    if(locating===controller) {
      locating=null;
      stopLocate.hidden=true;
      lock(false);
    }
  }
};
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
  el('recordPanel').open=false;
  updateRecord();
  validateText();
  revision.hidden=true;
  el('fields').disabled=true;
  el('candidate').textContent='';
  parentSelect.length=1;
  el('parentId').textContent='';
  clearReceipt();
}
function offer(row,state) {
  candidate={slot:row.slot,configuration:row.configuration,run:row.run,attempt:row.attempt,
    result:resultKey(state)};
  el('candidate').textContent=el('host').textContent+' · 种子 '+seed.value+' · 尝试 '+row.attempt;
  for(const [id,item] of parents) {
    if(item.source!==snapshot) continue;
    if(item.limit && remaining(item.limit)<=0) {
      parents.delete(id);
      continue;
    }
    limitDisplay(item.limit);
    parentSelect.add(new Option(item.label,id));
  }
  open.target='_blank';
  open.rel='noopener';
  revision.hidden=false;
  if(sameSource() && draft.seed===seed.value && !row.created &&
     ['configuration','run','attempt','slot','result'].every(k=>candidate[k]===draft.candidate[k])) {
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
  updateRecord();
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
// 回执号只放在当前页面内存。查询不携带取舍文字，不调用保存或任务入口。
let pendingSave=null, activeSave=null;
const lookupSave=el('lookupSave'), foundSave=el('foundSave');
function clearLookup() {
  pendingSave=null;
  foundSave.hidden=lookupSave.hidden=true;
  foundSave.removeAttribute('href');
}
function stopWaiting() {
  if(activeSave) activeSave.abort();
}
el('stopSave').onclick=el('stopLookup').onclick=stopWaiting;
async function readPanel(slot,signal) {
  const sent=performance.now();
  const r=await fetch('/api/'+slot,{signal,cache:'no-store',redirect:'error',headers:{'X-Preview':token}});
  if(!r.ok || signal.aborted) throw Error('preview');
  const end=r.headers.get('X-Preview-Expires-Ms');
  const left=r.headers.get('X-Preview-Remaining-Ms');
  if(end!=='none' || left!=='none') {
    const positive=value=>/^[1-9]\d*$/.test(value) && Number.isSafeInteger(Number(value));
    if(!positive(end) || !positive(left) || Number(left)>Number(end)) throw Error('preview');
    limitDisplay({wall:Number(end),tick:sent+Number(left)});
  }
  return r.json();
}
// 取舍可能在预览后编辑很久。只读复查，不带理由、评语或操作号。
async function checkSave(data,signal,wait,readSource) {
  const selected=candidate, stamp=sourceStamp, index=source.value;
  const parent=data.parent===null?null:parents.get(data.parent);
  if(!selected || !stamp || !snapshot || (data.parent!==null && parent?.source!==snapshot))
    throw Error('selection');
  let parentView=null;
  if(parent && !parent.historical) {
    // 本页新保存的父版不在启动清单中。重读选中的整个版本链。
    parentView=await wait(readPanel(parent.slot,signal));
    if(parentView.version!==data.parent || parentView.archived!==false || parentView.simulated!==true ||
       parentView.original_sha256!==el('sha').textContent || !successful(parentView,parent.attempt) ||
       resultKey(parentView)!==parent.result) throw Error('parent');
  }
  const state=await wait(readPanel(data.slot,signal));
  if(!submitted({...data,status:'succeeded'},state) ||
     resultKey(state)!==selected.result) throw Error('candidate');
  const record=await readSource('?index='+index);
  if(!sameView(state,record.data) ||
     (parentView && !sameVersionView(parentView,record.data))) throw Error('view');
  if(sourceRecord(record)!==stamp || stamp!==sourceStamp || index!==source.value ||
     candidate!==selected || parentSelect.selectedIndex<0 || (parentSelect.value || null)!==data.parent ||
     el('decision').value!==data.decision || el('reason').value!==data.reason ||
     el('comment').value!==data.comment) throw Error('changed');
}
async function versionRequest(path,data,accept) {
  const reading=path==='save-receipt';
  // 清空表单后仍按原项目核对。查回执仅发送操作号。
  const expected=reading?pendingSave.project:lookupProject;
  const button=el(reading?'stopLookup':'stopSave');
  const controller=new AbortController();
  activeSave=controller;
  const {signal}=controller;
  const {wait,timer,readRecord,readSource}=previewWindow(controller,()=>activeSave===controller);
  let sent=false;
  button.hidden=false;
  lookupSave.hidden=true;
  try {
    if(!reading) {
      await wait(checkSave(data,signal,wait,readSource));
      if(signal.aborted || activeSave!==controller) return;
      el('receipt').textContent='正在保存并核对版本…';
      sent=true;
    }
    const response=await wait(api(path,data,signal));
    // 只查回执时，第一次响应也携带授权期限。保存本身不要求该响应头。
    const row=reading ? (await readRecord(response,'X-Receipt-Expires-Ms')).data
      : await wait(response.json());
    if(row.operation!==data.operation || row.simulated!==true ||
       !Number.isSafeInteger(row.slot) || row.slot<0 ||
       !projectId(row.project) || (expected!==null && row.project!==expected) ||
       typeof row.version!=='string' || !/^[a-f0-9]{64}$/.test(row.version))
      throw Error('receipt');
    // 首次响应可能在浏览器内等待。只交回操作号，不重发保存内容。
    const final=await wait(api('save-receipt',{operation:data.operation},signal));
    const status=final.headers.get('X-Receipt-Project');
    const check=await readRecord(final,'X-Receipt-Expires-Ms');
    if(sourceRecord(check.data)!==sourceRecord(row) || !['active','archived'].includes(status))
      throw Error('changed');
    const label=projectLabel(row.project,expected);
    if(status==='archived') {
      parents.clear();
      clear(true);
      showSaved(row,'项目已归档，仅可回看',label);
    } else accept(row,label);
  } catch {
    if(activeSave!==controller) return;
    parents.clear();
    clear();
    if(!reading && !sent) {
      note.textContent=expiryNote(signal)+'尚未发送保存请求。请重新核对原图、校样结果和父版后再填写取舍。';
      return;
    }
    pendingSave={operation:data.operation,project:expected};
    note.textContent=expiryNote(signal)+(reading?'仍无法确认保存结果。':'版本保存结果未确认。')+
      '停止等待不会撤销保存。请先查回执，勿重复提交。重新核对或离开本页将清除查询入口。';
    lookupSave.hidden=false;
    lookupSave.focus();
  } finally {
    clearTimeout(timer);
    if(activeSave===controller) {
      activeSave=null;
      button.hidden=true;
      lock(false);
      if(!reading && !sent) el('reload').focus({preventScroll:true});
    }
  }
}
function projectLabel(id,expected) {
  // 项目归属只能用本次操作的来源号核对。查回执时表单可能已清空。
  return '项目 '+id+(expected===null?'（仅核对格式，请核实归属）':'');
}
function showSaved(row,message,label) {
  clearLookup();
  note.textContent=message+' · '+label+' · 版本 '+row.version;
  foundSave.href='/?slot='+row.slot+'#'+token;
  foundSave.hidden=false;
  foundSave.focus();
}
lookupSave.onclick=()=>{
  if(busy || !pendingSave) return;
  lock(true);
  note.textContent='正在核对本次保存与父版授权…';
  return versionRequest('save-receipt',{operation:pendingSave.operation},(row,label)=>showSaved(row,'已查到保存记录',label));
};
revision.onsubmit=async event=>{
  event.preventDefault();
  if(busy || !candidate || el('save').disabled || !validateText()) return;
  const selected=candidate;
  // 摘要仅留在本页，不改变保存协议和定位行。
  const {slot,configuration,run,attempt}=selected;
  const data={slot,configuration,run,attempt,operation:crypto.randomUUID().replaceAll('-',''),confirmed:el('approve').checked,parent:parentSelect.value || null,
    decision:el('decision').value,reason:el('reason').value,comment:el('comment').value};
  lock(true);
  el('approve').checked=false;
  clearReceipt();
  el('receipt').textContent='正在核对校样结果与父版…';
  await versionRequest('save',data,(row,project)=>{
    if(candidate!==selected) return;
    if(!parents.has(row.version)) {
      const label='种子 '+seed.value+' · '+el('decision').selectedOptions[0].textContent+
        ' · '+row.version.slice(0,12);
      parents.set(row.version,{source:snapshot,label,slot:row.slot,limit:deadline,
          attempt:selected.attempt,result:selected.result});
      parentSelect.add(new Option(label,row.version));
    }
    el('receipt').textContent='已保存 · '+project+' · 版本 '+row.version;
    reopen.href='/?slot='+row.slot+'#'+token;
    reopen.hidden=false;
  });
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
let auxRead=null;
const stopAux=el('stopAux');
stopAux.onclick=()=>auxRead?.abort();

// 只核对响应，不执行推理。四个入口共用取消、期限和显示前的来源检查。
async function auxiliary(path,input,status,fallback,render) {
  const stamp=sourceStamp;
  const controller=new AbortController();
  auxRead=controller;
  const {signal}=controller;
  const {wait,readSource,timer,timedOut}=previewWindow(controller,()=>auxRead===controller);
  const check=async()=>{
    const record=await readSource('?index='+input.source);
    if(sourceRecord(record)!==stamp || sourceStamp!==stamp ||
       Number(source.value)!==input.source || snapshot!==input.configuration)
      throw Error('changed');
  };
  lock(true);
  status.before(stopAux);
  stopAux.hidden=false;
  try {
    await check();
    const response=await wait(api(path,input,signal));
    const data=await wait(response.json());
    if(path==='sdxl-inputs' || path==='sdxl-canny') {
      const {receipt_sha256,...fields}=data.record;
      // 回执是单层 ASCII 键。摘要也必须包含在等待期限内。
      const canonical=JSON.stringify(fields,Object.keys(fields).sort());
      const actual=await wait(checksum(new Blob([canonical])));
      if(actual!==receipt_sha256) throw Error('receipt');
    }
    await check();
    render(data);
  } catch(error) {
    if(auxRead!==controller) return;
    rememberDraft();
    clear();
    note.textContent=signal.reason===displayExpired?'显示授权已到期。请重新核对原图。':
      timedOut()?'辅助核对超时。请检查本机服务后重新核对。':
      signal.aborted?'已停止等待辅助核对。请重新核对原图。':previewFailure(error,fallback);
    if(draft) note.textContent+=' 本页已暂存取舍。重新核对后确认同一任务可恢复。';
  } finally {
    clearTimeout(timer);
    if(auxRead===controller) {
      auxRead=null;
      stopAux.hidden=true;
      lock(false);
      if(signal.aborted) el('reload').focus({preventScroll:true});
    }
  }
}
measure.onclick=async ()=>{
  if(stopReason || busy || !snapshot || lengthPanel.hidden) return;
  const index=Number(source.value), selected=snapshot;
  clearLengths();
  lengthStatus.textContent='正在本机核对两套词表和模板…';
  return auxiliary('lengths',{source:index,configuration:selected},lengthStatus,
    '未能核对提示长度，请检查授权、模板与本机分词环境后重新核对。',data=>{
    if(snapshot!==selected || Number(source.value)!==index) {clearLengths();return;}
    if(data.source!==index || data.configuration!==selected) throw Error('configuration');
    renderLengths(data.report);
  });
};
const planPanel=el('planPanel'), planForm=el('planForm'), planStatus=el('planStatus');
let originalSeed=null;
let stopReason='';
const busyNote='本机核对正忙或已超时。请稍后重新读取原图再核对。';
const workerStopNote='本机预处理进程异常，已停止核对。请先检查运行环境，勿连续重试。';
function previewFailure(error,fallback) {
  if(stopReason) return stopReason;
  if(error?.message==='tokenizer-busy') return '分词器正忙。请稍后重新读取原图再核对。';
  if(error?.message==='preprocess-busy') return busyNote;
  return fallback;
}
async function inspectInputs() {
  if(stopReason) return;
  if(busy || el('cpuPanel').hidden || el('planResult').hidden || planPanel.hidden ||
     !snapshot || seed.value!==originalSeed) return;
  clearInputs();
  const opts=planOptions();
  const input={source:Number(source.value),configuration:snapshot,seed:Number(originalSeed),
               ...opts,draft_sha256:el('planDigest').textContent};
  const request=el('planRequest').textContent;
  const status=el('cpuStatus');
  status.textContent='正在本机复核词表、图像张量与时间步，请稍候…';
  return auxiliary('sdxl-inputs',input,status,
    '输入核对失败。请检查授权、登记版本和本机环境后重新核对。',({record:r,source:index,configuration})=>{
    if(input.configuration!==snapshot || input.source!==Number(source.value) ||
       seed.value!==originalSeed || input.draft_sha256!==el('planDigest').textContent ||
       JSON.stringify(opts)!==JSON.stringify(planOptions())) {
      clearPlan();
      return;
    }
    if(index!==input.source || configuration!==snapshot ||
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
  });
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
  if(stopReason || busy || !snapshot || planPanel.hidden || seed.value!==originalSeed) return;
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
  planStatus.textContent='正在复核本机来源、模板和词表…';
  return auxiliary('sdxl-draft',input,planStatus,
    '草案核对失败。请检查原件授权、配置与本机分词环境后重新核对。',data=>{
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
  });
}
const edgeImage=el('edgeImage'), edgeForm=el('edges'), edgeStatus=el('edgeStatus');
let seenEdges=null, edgeRead=null, sourceStamp=null;
const stopEdges=el('stopEdges');
stopEdges.onclick=()=>edgeRead?.abort();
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
  if(stopReason) return;
  const input=controlInput();
  if(busy || !input) return;
  clearControl();
  el('controlStatus').textContent='正在核对来源、原图与条件张量…';
  return auxiliary('sdxl-canny',input,el('controlStatus'),
    '条件输入核对失败。请检查授权、版本和本机配置后重新核对。',({record:r,source:index,configuration})=>{
    if(JSON.stringify(controlInput())!==JSON.stringify(input)) {clearControl();return;}
    if(index!==input.source || configuration!==input.configuration ||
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
  });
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
  if(busy || !snapshot || !sourceStamp) return;
  clearEdges();
  const low=el('edgeLow').valueAsNumber, high=el('edgeHigh').valueAsNumber;
  if(!(low<high)) {
    edgeStatus.textContent='请将低阈值设为小于高阈值的整数。';
    return;
  }
  const mode=el('edgeMode').value, index=Number(source.value), selected=snapshot;
  const stamp=sourceStamp;
  const controller=new AbortController();
  edgeRead=controller;
  const {signal}=controller;
  const {wait,readSource,timer,timedOut}=previewWindow(controller,()=>edgeRead===controller);
  stopEdges.hidden=false;
  const matches=()=>snapshot===selected && Number(source.value)===index &&
    low===el('edgeLow').valueAsNumber && high===el('edgeHigh').valueAsNumber && mode===el('edgeMode').value;
  lock(true);
  edgeStatus.textContent='正在核对授权并重算边缘…';
  try {
    const r=await wait(api('edges',{source:index,configuration:selected,low,high,mode},signal));
    const blob=await wait(r.blob());
    const raw=r.headers.get('x-edge-sha256');
    const pixels=r.headers.get('x-edge-pixels');
    const sum=await wait(checksum(blob));
    if(!/^(0|[1-9]\d*)$/.test(pixels??'') ||
       r.headers.get('x-edge-request')!==[selected,low,high,mode].join(':') ||
       blob.type!=='image/png' || !/^[0-9a-f]{64}$/.test(raw??'') ||
       r.headers.get('x-image-sha256')!==sum || (mode==='edges' && raw!==sum))
      throw Error('edge');
    if(!matches()) throw Error('selection');
    edgeImage.src=URL.createObjectURL(blob);
    await wait(edgeImage.decode());
    if(!matches()) throw Error('selection');
    const after=await readSource('?index='+index);
    if(!matches() || sourceRecord(after)!==stamp) throw Error('changed');
    if(Number(pixels)>edgeImage.naturalWidth*edgeImage.naturalHeight) throw Error('count');
    seenEdges={low,high,hash:raw,pixels:Number(pixels)};
    el('edgeHash').textContent=raw;
    el('edgeLabel').textContent=el('host').textContent+' · '+low+' / '+high+' · '+
      el('edgeMode').selectedOptions[0].textContent;
    el('edgeResult').hidden=false;
    edgeStatus.textContent=pixels==='0'?'未检测到边缘，可降低阈值再试。':
      '检测到 '+Number(pixels).toLocaleString('zh-CN')+' 个边缘像素。仅供查看。';
  } catch {
    if(edgeRead!==controller) return;
    rememberDraft();
    clear();
    edgeStatus.textContent=(expiryNote(signal) || (timedOut()?'等待边缘预览超时。':signal.aborted?'已停止等待边缘预览。':''))+
      '未能核验边缘图。请重新核对授权、源图与配置。';
    if(draft) edgeStatus.textContent+=' 已在本页暂存取舍。点「重新核对」后确认同一任务可恢复。切换视图、改种子或离开本页会丢弃草稿。';
    note.textContent=edgeStatus.textContent;
  } finally {
    clearTimeout(timer);
    if(edgeRead===controller) {
      edgeRead=null;
      stopEdges.hidden=true;
      lock(false);
      if(signal.aborted) el('reload').focus({preventScroll:true});
    }
  }
};
async function checksum(blob) {
  const sum=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer());
  return Array.from(new Uint8Array(sum),b=>b.toString(16).padStart(2,'0')).join('');
}
function lock(on) {
  busy=on;
  locatePanel.hidden=!lookupProject || !!candidate;
  el('locateFields').disabled=on || locatePanel.hidden;
  el('edgeInputs').disabled=on || !snapshot;
  el('planInputs').disabled=!!stopReason || on || !snapshot || planPanel.hidden || seed.value!==originalSeed;
  el('restoreInputs').disabled=el('planInputs').disabled;
  el('checkInputs').disabled=!!stopReason || el('planInputs').disabled;
  el('checkControl').disabled=!!stopReason || on || !controlInput();
  measure.disabled=!!stopReason || on || !snapshot || lengthPanel.hidden;
  updateSave();
  source.disabled=on || source.options.length===0;
  el('reload').disabled=on;
  confirm.disabled=seed.disabled=on || !snapshot;
  el('submit').disabled=on || !snapshot || !confirm.checked || !seed.validity.valid;
}
function reset() {
  resetLocate();
  clearLookup();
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
// 只使用已经核实的到期时刻，不轮询。切回标签页时也检查，不能靠回拨系统时钟延长显示。
let deadline=null, expiryTimer;
function remaining(limit) {
  return Math.min(limit.wall-Date.now(),limit.tick-performance.now());
}
// 清空页面后，仍按各自的等待信号区分显示到期和手动停止。
const displayExpired=new DOMException('Display expired','AbortError');
function expiryNote(signal) {
  return signal.reason===displayExpired?'显示授权已到期。':'';
}
function checkDisplay() {
  if(!deadline) return true;
  clearTimeout(expiryTimer);
  const delay=remaining(deadline);
  if(delay>0) {
    expiryTimer=setTimeout(checkDisplay,Math.min(2147483647,Math.ceil(delay)));
    return true;
  }
  // 只停止页面等待。已发出的写操作仍由原处理程序提示查回执。
  for(const read of [sourceRead,submission,activeSave,locating,auxRead,edgeRead]) read?.abort(displayExpired);
  parents.clear();
  draft=null;
  clear();
  lock(busy);
  note.textContent='显示授权已到期，已清空校样和记录。请重新核对。';
  return false;
}
function limitDisplay(limit) {
  if(!limit) return;
  deadline=deadline?{wall:Math.min(deadline.wall,limit.wall),tick:Math.min(deadline.tick,limit.tick)}:limit;
  if(!checkDisplay()) throw Error('expired');
}
window.addEventListener('focus',checkDisplay);
document.addEventListener('visibilitychange',checkDisplay);
function clear(keepDeadline=false) {
  if(!keepDeadline) {
    clearTimeout(expiryTimer);
    deadline=null;
  }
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
  lookupProject=null;
  sourceStamp=null;
  seed.value='';
  for(const id of ['host','sha','prompt','meta']) el(id).textContent='';
  image.hidden=true;
  if(image.hasAttribute('src')) URL.revokeObjectURL(image.src);
  image.removeAttribute('src');
}
async function api(path, body, signal) {
  const options={signal,cache:'no-store',redirect:'error',headers:{'X-Preview':token}};
  if(body) {
    options.method='POST';
    options.headers['Content-Type']='application/json';
    options.body=JSON.stringify(body);
  }
  const r=await fetch('/api/studio/'+path,options);
  if(signal?.aborted) throw Error('stale');
  if(r.status===503 && ['lengths','sdxl-draft','sdxl-inputs','sdxl-canny'].includes(path)) {
    const state=r.headers.get('X-Preprocess');
    const tokenizer=r.headers.get('X-Tokenizer');
    if(state==='stopped') stopReason=workerStopNote;
    else if(tokenizer==='stopped') stopReason='本机分词进程异常，已停止分词。请先检查运行环境，勿连续重试。';
    else if(state==='busy') throw Error('preprocess-busy');
    else if(tokenizer==='busy') throw Error('tokenizer-busy');
  }
  if(!r.ok) throw Error('request');
  return r;
}
// 只比较来自 JSON 的值。对象字段顺序没有含义，父版列表顺序仍须一致。
function sourceRecord(record) {
  return JSON.stringify(record,(_,value)=>
    value && typeof value==='object' && !Array.isArray(value)
      ? Object.fromEntries(Object.keys(value).sort().map(k=>[k,value[k]])) : value);
}
// 一次读取共用期限，取消后仍在解码的旧操作不能写回页面。
function previewWindow(controller,current) {
  const {signal}=controller;
  const start=performance.now(),wall=Date.now();
  let expired=false;
  function expire() {
    expired=true;
    controller.abort();
  }
  const timer=setTimeout(expire,30000);
  const stopped=new Promise((_,reject)=>{
    signal.addEventListener('abort',()=>reject(Error('stop')),{once:true});
  });
  // 请求、读取、摘要、解码和显示前复核共用期限。迟到的操作只能返回值，不能再写页面。
  async function wait(work) {
    const value=await Promise.race([work,stopped]);
    if(performance.now()-start>=30000 || Date.now()-wall>=30000) expire();
    if(signal.aborted || !current() || !checkDisplay()) throw Error('stale');
    return value;
  }
  const get=path=>api(path,null,signal);
  // 配置和历史父版的读取都要覆盖原图下载及解码的等待时间。
  async function readSource(query) {
    const response=await wait(get('source'+query));
    return readRecord(response,'X-Source-Expires-Ms');
  }
  function validUntil(expiry) {
    return expiry==='none' || Math.max(Date.now(),wall+(performance.now()-start))<Number(expiry);
  }
  async function readRecord(response,header) {
    const expiry=response.headers.get(header);
    if(expiry!=='none' && (!/^[1-9]\d*$/.test(expiry) || !Number.isSafeInteger(Number(expiry))))
      throw Error('expiry');
    // 已知的更短期限也约束正文读取。过期的旧回调不能改变新选择的时限。
    if(signal.aborted || !current() || !validUntil(expiry))
      throw Error('expired');
    if(expiry!=='none') limitDisplay({wall:Number(expiry),tick:start+(Number(expiry)-wall)});
    const data=await wait(response.json());
    if(signal.aborted || !current() || !validUntil(expiry))
      throw Error('expired');
    return {data,expiry};
  }
  return {wait,get,readSource,readRecord,validUntil,timer,timedOut:()=>expired};
}
// 先校验整份清单。空版本号会与“无父版”的选项共用空值，重复号会覆盖前一项。
function checkParents(list) {
  if(list===undefined) return;
  if(!Array.isArray(list)) throw Error('parents');
  const seen=new Set();
  for(const row of list) {
    if(typeof row?.version!=='string' || !/^[0-9a-f]{64}$/.test(row.version) ||
       seen.has(row.version) || !Number.isSafeInteger(row.seed) ||
       row.seed<0 || row.seed>4294967295) throw Error('parent');
    seen.add(row.version);
  }
}
let sourceRead=null;
const stopSource=el('stopSource');
stopSource.onclick=()=>sourceRead?.abort();
async function refresh() {
  if(busy) return;
  clear();
  lock(true);
  const controller=new AbortController();
  sourceRead=controller;
  const {signal}=controller;
  const {wait,get,readSource,timer,timedOut}=previewWindow(controller,()=>sourceRead===controller);
  stopSource.hidden=false;
  note.textContent='正在核对原图和配置…';
  try {
    if(!source.options.length) {
      const menu=await wait(get('sources?menu=true').then(r=>r.json()));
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
    const before=await readSource(query);
    const {data}=before;
    if(!['rhino','sketchup'].includes(data.host) ||
       !['perspective','orthographic'].includes(data.projection) ||
       !Number.isSafeInteger(data.version) || data.version<1) throw Error('source');
    checkParents(data.parents);
    // 旧版没有定位入口。已提供的项目号异常时，不能降级为旧版。
    if(data.lookup_project!==undefined && !projectId(data.lookup_project)) throw Error('project');
    const option=source.selectedOptions[0].dataset;
    if(option.configuration!==undefined &&
        (data.configuration!==option.configuration || String(data.version)!==option.version))
      throw Error('configuration');
    const blob=await wait(get('image'+query).then(r=>r.blob()));
    if(await wait(checksum(blob))!==data.sha256)
      throw Error('digest');
    image.src=URL.createObjectURL(blob);
    await wait(image.decode());
    if(query!=='?index='+source.value) throw Error('selection');
    const after=await readSource(query);
    if(query!=='?index='+source.value || sourceRecord(before)!==sourceRecord(after))
      throw Error('changed');
    sourceStamp=sourceRecord(after);
    image.hidden=false;
    el('host').textContent=(data.host==='rhino'?'Rhino':'SketchUp')+' · '+
      (data.projection==='perspective'?'透视':'平行');
    el('sha').textContent=data.sha256;
    el('prompt').textContent=data.prompt;
    el('meta').textContent='提示 v'+data.version+' · '+data.model;
    seed.value=String(data.seed);
    snapshot=data.configuration;
    lookupProject=data.lookup_project ?? null;
    lengthPanel.hidden=data.length_preview!==true;
    originalSeed=seed.value;
    planPanel.hidden=lengthPanel.hidden || data.draft_preview!==true;
    el('cpuPanel').hidden=planPanel.hidden || data.input_preview!==true;
    el('controlPanel').hidden=el('cpuPanel').hidden || data.canny_preview!==true;
    // 只替换这份配置的指定父版，保留本页新保存的版本。
    for(const [id,item] of parents) {
      if(item.historical && item.source===snapshot) parents.delete(id);
    }
    for(const item of data.parents??[]) {
      const label='已核对历史版 · 种子 '+item.seed+' · '+item.version.slice(0,12);
      parents.set(item.version,{source:snapshot,label,historical:true});
    }
    note.textContent='已核对原图和登记摘要。';
    if(sameSource()) {
      seed.value=draft.seed;
      clearPlan();
      note.textContent+=' 已保留原种子，请确认同一任务后核对暂存取舍。';
    }
  } catch {
    if(sourceRead!==controller) return;
    parents.clear();
    clear();
    note.textContent=signal.reason===displayExpired?'显示授权已到期。请重新核对原图。':
      timedOut()?'核对原图超时。请检查本机服务后重新核对。':
      signal.aborted?'已停止读取原图。可以重新核对。':'无法核对原图或配置，请检查授权和本机服务。';
  } finally {
    clearTimeout(timer);
    if(sourceRead===controller) {
      sourceRead=null;
      stopSource.hidden=true;
      lock(false);
      if(signal.aborted) el('reload').focus({preventScroll:true});
    }
  }
}
// 停止只影响本页等待，不能推断服务端没有写入任务。
let submission=null;
const stopSubmit=el('stopSubmit');
stopSubmit.onclick=()=>submission?.abort();
function submitted(row,state) {
  const last=state.attempts?.at(-1);
  return state.version===undefined &&
    state.simulated===true && state.archived===false && state.stale===false &&
    state.run===row.run && state.original_sha256===el('sha').textContent &&
    Number.isSafeInteger(last?.number) && last.number===state.attempts.length &&
    state.selected===last.number && row.status===last.status &&
    (row.attempt===undefined || row.attempt===last.number) &&
    (row.status==='succeeded' ? successful(state,last.number) :
      validHistory(state.attempts,last.number,row.status) && state.effective===null &&
      state.output===null && state.output_sha256===null &&
      typeof state.retryable==='boolean' && (!state.retryable || row.status==='failed'));
}
el('edit').onsubmit=async event=>{
  event.preventDefault();
  if(busy || el('submit').disabled || !snapshot || !sourceStamp) return;
  const body={source:Number(source.value),configuration:snapshot,seed:seed.valueAsNumber,confirmed:true};
  lock(true);
  reset();
  note.textContent='正在核对原图和指定父版…';
  const stamp=sourceStamp;
  const controller=new AbortController();
  submission=controller;
  const {signal}=controller;
  const {wait,readSource,timer,timedOut}=previewWindow(controller,()=>submission===controller);
  let sent=false;
  function current() {
    if(signal.aborted || submission!==controller || sourceStamp!==stamp || snapshot!==body.configuration ||
       Number(source.value)!==body.source || seed.valueAsNumber!==body.seed) throw Error('stale');
  }
  async function verifySource() {
    const record=await readSource('?index='+body.source);
    if(sourceRecord(record)!==stamp) throw Error('changed');
    return record.data;
  }
  stopSubmit.hidden=false;
  try {
    const submittedSource=await verifySource();
    current();
    note.textContent='正在提交本机模拟任务…';
    sent=true;
    const row=await wait(api('submit',body,signal).then(r=>r.json()));
    current();
    if(row.simulated!==true || typeof row.created!=='boolean' ||
       !Number.isSafeInteger(row.slot) || row.slot<0 ||
       typeof row.run!=='string' || !/^run_[0-9a-f]{24}$/.test(row.run) ||
       typeof row.configuration!=='string' || !/^[0-9a-f]{64}$/.test(row.configuration) ||
       !['succeeded','failed','running'].includes(row.status) ||
       (row.status==='running' && (!projectId(row.project) ||
        (lookupProject!==null && row.project!==lookupProject))) ||
       (row.can_save!==undefined && (row.can_save!==true || row.status!=='succeeded')) ||
       ((row.status==='running' || row.can_save) && !Number.isSafeInteger(row.attempt)))
      throw Error('receipt');
    // 复用只读预览入口，重新核对原件、结果和有效尝试。提交前后所有请求共用一个期限。
    const state=await wait(readPanel(row.slot,signal));
    current();
    if(!submitted(row,state) || !sameView(state,submittedSource)) throw Error('changed');
    // 任务状态不含启动时指定的父版，展示取舍表单前另查来源。
    await verifySource();
    current();
    note.textContent=(row.created?'新建任务':'已有任务')+' · '+
      ({failed:'失败',running:'运行中',succeeded:'已完成'})[row.status]+' · '+row.run;
    if(row.status==='running') {
      el('ids').textContent=projectLabel(row.project,lookupProject)+' · 配置 '+row.configuration+
        ' · 任务 '+row.run+' · 尝试 '+row.attempt;
      el('recovery').hidden=false;
    }
    open.textContent=({failed:'查看原图与失败原因',running:'查看原图与任务状态',
      succeeded:'查看原图与校样'})[row.status];
    open.href='/?slot='+row.slot+'#'+token;
    if(row.can_save && row.status==='succeeded') offer(row,state);
    open.hidden=false;
  } catch {
    if(submission!==controller) return;
    parents.clear();
    clear();
    note.textContent=(expiryNote(signal) || (timedOut()?'等待校样超时。':signal.aborted?'已停止等待校样。':''))+
      (sent?'提交结果未确认，请重新核对。停止等待不会撤销任务。再提交相同配置会返回已有任务，不会自动重试。若上次未建任务，本次将新建。':
        '尚未提交校样，请重新核对原图、提示和指定父版。');
  } finally {
    clearTimeout(timer);
    if(submission===controller) {
      submission=null;
      stopSubmit.hidden=true;
      lock(false);
      if(signal.aborted) el('reload').focus({preventScroll:true});
    }
  }
};
source.onchange=()=>{draft=null;refresh();};
el('reload').onclick=refresh;
seed.oninput=()=>{draft=null;reset();el('priorPlan').value='';clearPlan();lock(busy);};
confirm.onchange=()=>lock(busy);
window.addEventListener('pagehide',()=>{
  if(locating) {
    locating.abort();
    locating=null;
    stopLocate.hidden=true;
    lock(false);
  }
  if(submission) {
    submission.abort();
    submission=null;
    stopSubmit.hidden=true;
    lock(false);
  }
  if(activeSave) {
    stopWaiting();
    activeSave=null;
    el('stopSave').hidden=el('stopLookup').hidden=true;
    lock(false);
  }
  draft=null;
  parents.clear();
  clear();
  if(auxRead) {
    auxRead.abort();
    auxRead=null;
    stopAux.hidden=true;
    lock(false);
  }
  if(edgeRead) {
    edgeRead.abort();
    edgeRead=null;
    stopEdges.hidden=true;
    lock(false);
  }
  if(sourceRead) {
    sourceRead.abort();
    sourceRead=null;
    stopSource.hidden=true;
    lock(false);
  }
});
window.addEventListener('pageshow',e=>{if(e.persisted) refresh();});
refresh();
