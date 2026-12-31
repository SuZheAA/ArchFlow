const $ = id => document.getElementById(id);
const token = location.hash.slice(1);
const labels = {running:'执行中', failed:'失败', succeeded:'成功'};
const figures = ['original','output'].map(id => {
  const container = $(id);
  const button = container.querySelector('button');
  const area = container.querySelector('div');
  let name = id === 'original' ? '原图' : '结果';
  const image = container.querySelector('img');
  function zoom(on) {
    area.classList.toggle('large',on);
    button.textContent = on ? '适合窗口' : '放大'+name;
    button.setAttribute('aria-pressed',String(on));
  }
  button.onclick = () => zoom(!area.classList.contains('large'));
  return {
    id,
    caption(paired) {
      const left=id==='original';
      name=left ? (paired?'对照版':'原图') : (paired?'当前版':'结果');
      const title=left ? (paired?'对照版 · 模拟结果':'原始导图') : (paired?'当前版 · 模拟结果':'模拟结果');
      $(left?'leftTitle':'rightTitle').textContent=title;
      image.alt=title;
      area.setAttribute('aria-label',name+'滚动区域');
      zoom(false);
    },
    reset() {
      image.hidden = button.disabled = true;
      if (image.hasAttribute('src')) URL.revokeObjectURL(image.src);
      image.removeAttribute('src');
      area.scrollTo(0,0);
      container.querySelector('small').textContent='';
      zoom(false);
    },
    async prepare(blob) {
      image.src = URL.createObjectURL(blob);
      await image.decode();
    },
    reveal(size) {
      container.querySelector('small').textContent = size.width+' × '+size.height;
      image.hidden = button.disabled = false;
    }
  };
});
const slot=$('slot'), attempt=$('attempt'), retry=$('retry'), status=$('status');
const guidance=$('guidance');
const fixes=new Map([
  ['SOURCE_MISMATCH','核对宿主视图、相机与原图的对应关系。'],
  ['DIGEST_MISMATCH','用备份核对文件摘要，保留原登记记录。'],
  ['REF_MISSING','核对来源、模板版本和引用是否完整。'],
  ['VERSION_STALE','核对来源视图、相机参数，以及模板和模型能力版本。'],
  ['AUTH_DENIED','先核实素材使用授权。'],
  ['OUT_OF_MEMORY','检查可用内存。'],
  ['STORAGE_FAILED','检查剩余空间和写入权限。'],
  ['TIMEOUT','确认上次计算已经停止。'],
  ['INTERRUPTED','确认上次计算已经停止。'],
  ['TRANSFORM_INVALID','检查图像尺寸、帧数和解码限制。'],
  ['ASSET_CORRUPT','核对输入文件和图像解码状态。']
]);
function explainFailure(data,row) {
  if (row.status!=='failed') return;
  const hint=fixes.get(row.error)??'核对输入与任务记录。';
  if (data.archived || data.stale || data.version)
    guidance.textContent='当前记录只读。'+hint;
  else if (row.number!==data.attempts.length)
    guidance.textContent='这是历史尝试。点击刷新查看最新状态。';
  else if (data.retryable)
    guidance.textContent=hint+'排除故障后可按原配置手动重试。';
  else
    guidance.textContent='此任务不可重试。'+hint+'核验通过后，使用修正后的配置新建任务。相同配置会返回原任务。';
  guidance.hidden=false;
}
const peer=$('peer'), hint=$('hint').textContent;
const choices=new Map([['keep','保留'],['revise','修改'],['reject','舍弃']]);
const settings=data=>Array.isArray(data.settings)
  ? data.settings.map(s=>(s.name==='seed'?'种子':s.name)+' '+s.value).join(' · ') || '无参数'
  : '未提供';
const model=data=>data.model
  ? [data.model.model_id,data.model.revision].filter(Boolean).join(' · ') : '未提供';
function recorded(data) {
  const stamp=data.recorded_at;
  return typeof stamp==='string' &&
    /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$/.test(stamp)
    ? stamp.replace('T',' ').replace('Z',' UTC') : '未记录';
}
function describe(note,data) {
  const summary=document.createElement('summary');
  summary.textContent=[data.version.slice(0,8), settings(data), choices.get(data.decision)??'未提供',
    '尝试 #'+data.selected, data.archived?'已归档':data.stale?'配置已换版':null].filter(Boolean).join(' · ');
  const code=document.createElement('code');
  code.textContent=data.version;
  const info=document.createElement('p');
  info.textContent=['提示版本 '+(data.brief_version==null?'未提供':'v'+data.brief_version),
    model(data),'首次保存 '+recorded(data)].join(' · ');
  note.replaceChildren(summary,code,info);
  note.hidden=false;
}
function comparable(data) {
  return typeof data.version==='string' && /^[a-f0-9]{64}$/.test(data.version) &&
    data.simulated===true && data.output && !data.retryable &&
    data.selected===data.effective && data.attempts[data.selected-1]?.status==='succeeded';
}
// 比较两次返回的 JSON，字段顺序不影响判定，尝试和参数数组仍按原顺序核对。
function sameRecord(a,b) {
  if(a===b) return true;
  if(!a || !b || typeof a!=='object' || typeof b!=='object' ||
      Array.isArray(a)!==Array.isArray(b)) return false;
  const keys=Object.keys(a);
  return keys.length===Object.keys(b).length &&
    keys.every(key=>Object.hasOwn(b,key) && sameRecord(a[key],b[key]));
}
// 未知来源不能按另一种宿主或投影显示。旧回执允许未记录提示版本。
// 两次一致的回包也可能都指向另一次尝试。先核对请求和账本，再取图。
function checkView(data, requested=null) {
  const {attempts,selected,effective,retryable}=data;
  if(!Array.isArray(attempts) || !attempts.length || !Number.isSafeInteger(selected) ||
     selected<1 || selected>attempts.length || selected!==(requested ?? attempts.length))
    throw Error('attempt');
  for(const [index,row] of attempts.entries()) {
    if(row.number!==index+1 || typeof row.status!=='string' || !Object.hasOwn(labels,row.status) ||
       (index<attempts.length-1 && row.status!=='failed') ||
       !Number.isSafeInteger(row.late) || row.late<0 ||
       (row.status==='running' && row.late!==0)) throw Error('attempt');
  }
  const last=attempts.at(-1);
  if(effective!==(last.status==='succeeded'?last.number:null) ||
     Boolean(data.output)!==(effective===selected) || typeof retryable!=='boolean' ||
     (retryable && (selected!==last.number || last.status!=='failed' ||
       data.archived || data.stale || data.version!=null))) throw Error('attempt');
  if(!['rhino','sketchup'].includes(data.host) ||
     !['perspective','orthographic'].includes(data.projection) ||
     (data.brief_version!=null &&
      (!Number.isSafeInteger(data.brief_version) || data.brief_version<1))) throw Error('view');
}
function sameView(a,b) {
  return a.host===b.host && a.projection===b.projection;
}
function describeInputs(report, left, right) {
  const fields={camera:'相机记录',normalized:'标准图字节',template:'模板快照',
    prompt:'编译提示',model:'模型标识和修订',settings:'请求参数及来源'};
  if (!Array.isArray(report.versions) || report.versions.length!==2 ||
      report.versions[0]!==left || report.versions[1]!==right ||
      !report.same || Object.keys(report.same).length!==Object.keys(fields).length)
    throw Error('pair');
  const same=['原图字节'], changed=[];
  for (const [key,label] of Object.entries(fields)) {
    if(typeof report.same[key]!=='boolean') throw Error('pair');
    (report.same[key]?same:changed).push(label);
  }
  const rows=[];
  for (const [name,values] of [['有差异',changed],['一致',same]]) {
    if (!values.length) continue;
    const line=document.createElement('div');
    line.textContent=name+'　'+values.join('、');
    if (values===changed) line.className='changed';
    rows.push(line);
  }
  return rows;
}
async function verifyImage(blob,expected) {
  if(!blob || typeof expected!=='string' || !/^[0-9a-f]{64}$/.test(expected))
    throw Error('digest');
  const bytes=await crypto.subtle.digest('SHA-256',await blob.arrayBuffer());
  const actual=Array.from(new Uint8Array(bytes),v=>v.toString(16).padStart(2,'0')).join('');
  if(actual!==expected) throw Error('digest');
}
async function sameBytes(a,b) {
  if (a.size!==b.size) return false;
  const [first,second]=await Promise.all([a.arrayBuffer(),b.arrayBuffer()]);
  const other=new Uint8Array(second);
  return new Uint8Array(first).every((v,i)=>v===other[i]);
}
// 绝对到期时刻与从发起请求算起的剩余时长，取先到的一项。
// 仅对本机已得到的有效期设定计时，不轮询授权或自动重新请求。
function windowLimit() {
  let wall=Infinity, tick=Infinity;
  function left() {
    return Math.min(wall-Date.now(),tick-performance.now());
  }
  function include(response,start) {
    const end=response.headers.get('X-Preview-Expires-Ms');
    const remaining=response.headers.get('X-Preview-Remaining-Ms');
    const positive=s=>/^[1-9]\d*$/.test(s) && Number.isSafeInteger(Number(s));
    if(end!=='none' || remaining!=='none') {
      if(!positive(end) || !positive(remaining) || Number(remaining)>Number(end))
        throw Error('limit');
      wall=Math.min(wall,Number(end));
      tick=Math.min(tick,start+Number(remaining));
    }
    if(left()<=0) throw Error('expired');
  }
  return {include,left};
}
let visible=null;
function watch(limits,expired) {
  let timer;
  function cancel() {
    clearTimeout(timer);
    window.removeEventListener('focus',check);
    document.removeEventListener('visibilitychange',check);
  }
  function check() {
    clearTimeout(timer);
    const delay=limits.left();
    if(delay<=0) {
      cancel();
      expired();
    } else if(Number.isFinite(delay)) {
      timer=setTimeout(check,Math.min(2147483647,Math.ceil(delay)));
    }
  }
  window.addEventListener('focus',check);
  document.addEventListener('visibilitychange',check);
  check();
  return cancel;
}
function expireDisplay(epoch) {
  if(epoch!==menuEpoch) return;
  clear();
  attempt.replaceChildren();
  status.textContent='预览授权已到期，已清空图像和记录。请刷新核对。';
}
let menuWatch=null;
let menuEpoch=0, menuController=null;
const menuStatus=$('menuStatus');
function menuMessage(message) {
  menuStatus.textContent=message;
  menuStatus.hidden=!message;
}
async function labelVersions(id, data, selected) {
  const epoch=menuEpoch;
  function label(option, value) {
    if (typeof value==='string' && /^[a-f0-9]{64}$/.test(value))
      option.textContent='任务 '+(option.index+1)+' · '+value.slice(0,8);
  }
  label(slot.options[Number(id)],data.version);
  if (selected) label(slot.options[Number(selected)],peer.selectedOptions[0].dataset.version);
  const options=[...slot.options].filter(o=>o.value!==id && o.value!==selected);
  if (!options.length) return;
  // 另行核对可选版本。切换或超时只结束这次菜单读取，不撤销已核验的当前画面。
  const controller=new AbortController();
  menuController=controller;
  const start=Date.now(), tick=performance.now(), limit=30000;
  const limits=windowLimit();
  function expireMenu() {
    if(epoch!==menuEpoch) return;
    controller.abort();
    for(const option of options) option.textContent='任务 '+(option.index+1);
    for(const option of [...peer.options])
      if(option.value && option.value!==selected) option.remove();
    $('compare').hidden=!selected;
    menuMessage('其他版本的显示时间已到，请刷新重查。');
  }
  let different=0, incomplete=false;
  menuMessage('正在核对其他版本…');
  function cancel() {
    if (epoch!==menuEpoch || controller.signal.aborted) return;
    controller.abort();
    menuMessage('其他版本核对超时，仅列出已核对项。可刷新重查。');
  }
  function stale() {
    if (Date.now()-start>=limit || performance.now()-tick>=limit) cancel();
    return epoch!==menuEpoch || controller.signal.aborted;
  }
  const timer=setTimeout(cancel,limit);
  try {
    for (const option of options) {
      if (stale()) return;
      try {
        const sent=performance.now();
        const reply=await api(option.value,'GET',controller.signal);
        const other=await reply.json();
        if (stale()) return;
        limits.include(reply,sent);
        menuWatch?.();
        menuWatch=watch(limits,expireMenu);
        if (stale()) return;
        checkView(other);
        label(option,other.version);
        if (!comparable(data) || !comparable(other) ||
            data.version===other.version || !sameView(data,other)) continue;
        if (typeof other.original_sha256!=='string' || !/^[0-9a-f]{64}$/.test(other.original_sha256)) {
          incomplete=true;
          continue;
        }
        if (other.original_sha256!==data.original_sha256) {
          different++;
          continue;
        }
        const item=new Option(option.textContent,option.value);
        item.dataset.version=other.version;
        peer.add(item);
        $('compare').hidden=false;
      } catch {
        if (stale()) return;
        incomplete=true;
      }
    }
    if (!stale()) menuMessage([
      different?'已从对照列表排除 '+different+' 个原图摘要不同的版本。':'',
      incomplete?'部分任务未能核对，可刷新重查。':''
    ].join(' ').trim());
  } finally {
    clearTimeout(timer);
    if (menuController===controller) menuController=null;
  }
}
function clear() {
  ++menuEpoch;
  visible?.();
  menuWatch?.();
  visible=menuWatch=null;
  menuController?.abort();
  menuController=null;
  menuMessage('');
  for (const option of slot.options) option.textContent='任务 '+(option.index+1);
  figures.forEach(f=>{f.reset();f.caption(false)});
  peer.replaceChildren(new Option('原始导图',''));
  $('compare').hidden=true;
  $('differences').replaceChildren();
  $('differences').hidden=true;
  for (const note of [$('pairNote'),$('currentNote')]) {
    note.replaceChildren();
    note.open=false;
    note.hidden=true;
  }
  $('hint').textContent=hint;
  $('output').querySelector('span').hidden=false;
  $('detail').textContent='';
  $('snapshot').hidden=true;
  for(const id of ['version','brief','model','settings','choice','recorded']) $(id).textContent='';
  guidance.hidden=true;
  guidance.textContent='';
  retry.hidden=true;
}
async function api(path, method='GET', signal) {
  const r=await fetch('/api/'+path,{method,signal,cache:'no-store',redirect:'error',headers:{'X-Preview':token}});
  if (!r.ok) throw Error('无法核验该任务。请检查授权、文件和最新尝试号。');
  return r;
}
let active=null;
$('stop').onclick=()=>active?.stop('已停止等待。');
async function load(mode) {
  if (active!==null) return;
  const chosen=attempt.value;
  const selected=mode==='compare'?peer.value:'';
  const expected=$('version').textContent;
  const against=peer.selectedOptions[0]?.dataset.version;
  clear();
  attempt.replaceChildren();
  const epoch=menuEpoch;
  const limits=windowLimit();
  const controller=new AbortController();
  const actions=[slot,attempt,$('refresh'),retry,peer];
  const limit=30000, start=Date.now(), tick=performance.now();
  const uncertain='重试可能已提交，请先刷新核对最新尝试号。不会自动重试。';
  let pendingWatch=null;
  function finish() {
    if(active?.epoch!==epoch) return;
    active=null;
    pendingWatch?.();
    clearTimeout(deadline);
    $('stop').hidden=true;
    actions.forEach(a=>a.disabled=false);
  }
  function stop(reason) {
    if(active?.epoch!==epoch) return;
    controller.abort();
    clear();
    attempt.replaceChildren();
    finish();
    status.textContent=reason+(mode==='retry'?uncertain:'请刷新后重新读取。');
    $('refresh').focus({preventScroll:true});
  }
  function expireRead() {
    stop('预览授权已到期。');
  }
  function obsolete() {
    if(epoch!==menuEpoch) return true;
    if(limits.left()<=0) {
      expireRead();
      return true;
    }
    if(Date.now()-start<limit && performance.now()-tick<limit) return false;
    stop('等待超时。');
    return true;
  }
  function request(path,method) {
    if(obsolete()) throw Error('stopped');
    return api(path,method,controller.signal);
  }
  async function state(path) {
    const sent=performance.now();
    const reply=await request(path);
    if(obsolete()) throw Error('stopped');
    // 收到状态头就限制后续等待，正文、解码与末次复核共用最早期限。
    limits.include(reply,sent);
    pendingWatch?.();
    pendingWatch=watch(limits,expireRead);
    if(obsolete()) throw Error('stopped');
    const result=await reply.json();
    if(obsolete()) throw Error('stopped');
    return result;
  }
  const deadline=setTimeout(()=>stop('等待超时。'),limit);
  active={epoch,stop};
  actions.forEach(a=>a.disabled=true);
  $('stop').hidden=false;
  status.textContent=mode==='retry'?'已请求新尝试，停止等待不会撤销已提交的重试。':'正在核验文件…';
  try {
    if (!slot.options.length) {
      const n=await (await request('count')).json();
      if(obsolete()) return;
      const initial=new URLSearchParams(location.search).get('slot');
      if(initial!==null && (!/^(0|[1-9]\d*)$/.test(initial) || Number(initial)>=n))
        throw Error('slot');
      for(let i=0;i<n;i++) slot.add(new Option('任务 '+(i+1),String(i)));
      if(initial!==null) slot.value=initial;
    }
    const id=slot.value;
    const statePath=id+(mode==='select'?'?number='+chosen:'');
    const data=mode==='retry' ? await (await request(id+'/'+chosen+'/retry','POST')).json()
      : await state(statePath);
    if(obsolete()) return;
    checkView(data,mode==='select'?Number(chosen):null);
    if(mode==='retry' && data.selected!==Number(chosen)+1) throw Error('attempt');
    const row=data.attempts[data.selected-1];
    const blobs=await Promise.all(figures.map(async f=>data[f.id]?
      (await request(id+'/'+row.number+'/'+f.id)).blob():null));
    // Verify the exact responses for this attempt before publishing either image.
    if(!blobs[1] && data.output_sha256!==null) throw Error('digest');
    await Promise.all([verifyImage(blobs[0],data.original_sha256),
      blobs[1] && verifyImage(blobs[1],data.output_sha256)]);
    if(obsolete()) return;
    let other=null, comparison=null;
    if(selected) {
      other=await state(selected);
      checkView(other);
      if(!comparable(data) || data.version!==expected || !comparable(other) ||
         other.version!==against || data.version===other.version || !sameView(data,other))
        throw Error('version');
      const path=selected+'/'+other.selected+'/';
      const input=await (await request(path+'original')).blob();
      if(!await sameBytes(blobs[0],input)) throw Error('different input');
      if(other.original_sha256!==data.original_sha256) throw Error('digest');
      blobs[0]=await (await request(path+'output')).blob();
      await verifyImage(blobs[0],other.output_sha256);
      if(obsolete()) return;
      const report=await (await request('compare/'+selected+'/'+id+'/summary')).json();
      comparison=describeInputs(report,against,expected);
    }
    // 解码可能跨过授权有效期。两图均保持隐藏，解码结束后再核对当前记录。
    if(obsolete()) return;
    await Promise.all(figures.map((f,i)=>blobs[i] && f.prepare(blobs[i])));
    if(obsolete()) return;
    if(selected) {
      // 第二版读取时第一版可能已被撤权。成对显示前重新核验两个已选任务。
      const latest=await Promise.all([id,selected].map(state));
      if(!sameRecord(latest,[data,other])) throw Error('changed');
    } else {
      // 读图期间父版可能撤权，旧尝试也可能收到迟到回执。显示前只读复查，不重复重试。
      const latest=await state(statePath);
      if(!sameRecord(latest,data)) throw Error('changed');
    }
    if(obsolete()) return;
    pendingWatch?.();
    pendingWatch=null;
    visible=watch(limits,()=>expireDisplay(epoch));
    if(obsolete()) return;
    attempt.replaceChildren(...data.attempts.map(a=>
      new Option('#'+a.number+' · '+labels[a.status],a.number,false,a.number===data.selected)));
    for(let i=0;i<figures.length;i++) {
      const f=figures[i];
      f.caption(!!other);
      if(blobs[i]) f.reveal(i===0 && other?other.output:data[f.id]);
    }
    if(other) {
      const label='任务 '+(Number(selected)+1)+' · '+other.version.slice(0,8);
      const option=new Option(label,selected,true,true);
      option.dataset.version=other.version;
      peer.add(option);
      $('compare').hidden=false;
      describe($('pairNote'),other);
      describe($('currentNote'),data);
      $('differences').replaceChildren(...comparison);
      $('differences').hidden=false;
      $('hint').textContent='点击版本号查看详情。仅核对已存记录，两侧同为空值也算一致。原图字节相同也可能引用不同登记或父版。未验证实际机位或生成质量。';
    }
    $('output').querySelector('span').hidden=!!data.output;
    $('detail').textContent=[data.host==='rhino'?'Rhino':'SketchUp',
      data.projection==='perspective'?'透视':'平行',data.run].join(' · ');
    if (data.version) {
      $('version').textContent=data.version;
      $('brief').textContent=data.brief_version==null?'未提供':'v'+data.brief_version;
      $('model').textContent=model(data);
      $('settings').textContent=settings(data);
      $('choice').textContent=choices.get(data.decision)??'未提供';
      $('recorded').textContent=recorded(data);
      $('snapshot').hidden=!!other;
      void labelVersions(id,data,selected);
    }
    status.textContent=[data.archived?'已归档 · 只读':data.stale?'配置已换版 · 只读':null,'尝试 #'+row.number,labels[row.status],row.error,
      data.effective?'有效结果 #'+data.effective:'暂无有效结果',
      '本次迟到回执 '+row.late+' 条'].filter(Boolean).join(' · ');
    explainFailure(data,row);
    retry.hidden=!data.retryable;
  } catch (error) {
    if(obsolete()) return;
    clear();
    attempt.replaceChildren();
    if (error?.message==='digest') {
      status.textContent='图片摘要与所选记录不符，已清空预览。'+
        (mode==='retry'?uncertain:'请刷新后核对。');
      return;
    }
    if (error?.message==='different input') {
      status.textContent='两版原图字节不同，不能并排对照。请刷新回到当前任务。';
      return;
    }
    status.textContent=mode==='retry'?uncertain:'未能验证授权、文件或尝试状态。请刷新后核对，系统不会自动重试。';
  } finally {
    finish();
  }
}
peer.onchange=()=>load('compare');
slot.onchange=()=>load('latest');
attempt.onchange=()=>load('select');
$('refresh').onclick=()=>load('latest');
retry.onclick=()=>load('retry');
window.addEventListener('pagehide',()=>{
  active?.stop('');
  clear();
  attempt.replaceChildren();
  status.textContent='';
});
window.addEventListener('pageshow',e=>{if(e.persisted) load('latest')});
load('latest');
