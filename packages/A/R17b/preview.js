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
    async show(blob, size, epoch) {
      image.src = URL.createObjectURL(blob);
      await image.decode();
      if (menuEpoch!==epoch) return;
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
  ['VERSION_STALE','核对当前模板与模型能力版本。'],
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
async function sameBytes(a,b) {
  if (a.size!==b.size) return false;
  const [first,second]=await Promise.all([a.arrayBuffer(),b.arrayBuffer()]);
  const other=new Uint8Array(second);
  return new Uint8Array(first).every((v,i)=>v===other[i]);
}
let menuEpoch=0;
async function labelVersions(id, data, selected) {
  const epoch=menuEpoch;
  function label(option, value) {
    if (typeof value==='string' && /^[a-f0-9]{64}$/.test(value))
      option.textContent='任务 '+(option.index+1)+' · '+value.slice(0,8);
  }
  label(slot.options[Number(id)],data.version);
  for (const option of slot.options) {
    if (option.value===id) continue;
    if (menuEpoch!==epoch) return;
    try {
      const other=await (await api(option.value)).json();
      if (menuEpoch!==epoch) return;
      label(option,other.version);
      if (option.value!==selected && comparable(data) && comparable(other) &&
          data.version!==other.version && sameView(data,other)) {
        const item=new Option(option.textContent,option.value);
        item.dataset.version=other.version;
        peer.add(item);
        $('compare').hidden=false;
      }
    } catch {
      // A denied record keeps its neutral task number.
    }
  }
}
function clear() {
  ++menuEpoch;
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
async function api(path, method='GET') {
  const r=await fetch('/api/'+path,{method,cache:'no-store',headers:{'X-Preview':token}});
  if (!r.ok) throw Error('无法核验该任务。请检查授权、文件和最新尝试号。');
  return r;
}
let active=null;
async function load(mode) {
  if (active!==null) return;
  const selected=mode==='compare'?peer.value:'';
  const expected=$('version').textContent;
  const against=peer.selectedOptions[0]?.dataset.version;
  clear();
  const epoch=menuEpoch;
  active=epoch;
  const actions=[slot,attempt,$('refresh'),retry,peer];
  actions.forEach(a=>a.disabled=true);
  status.textContent=mode==='retry'?'已请求新尝试…':'正在核验文件…';
  try {
    if (!slot.options.length) {
      const n=await (await api('count')).json();
      if(epoch!==menuEpoch) return;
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
    if(epoch!==menuEpoch) return;
    attempt.replaceChildren(...data.attempts.map(a=>
      new Option('#'+a.number+' · '+labels[a.status],a.number,false,a.number===data.selected)));
    const row=data.attempts[data.selected-1];
    const blobs=await Promise.all(figures.map(async f=>data[f.id]?
      (await api(id+'/'+row.number+'/'+f.id)).blob():null));
    let other=null, comparison=null;
    if(selected) {
      other=await (await api(selected)).json();
      if(!comparable(data) || data.version!==expected || !comparable(other) ||
         other.version!==against || data.version===other.version || !sameView(data,other))
        throw Error('version');
      const path=selected+'/'+other.selected+'/';
      const input=await (await api(path+'original')).blob();
      if(!await sameBytes(blobs[0],input)) throw Error('different input');
      blobs[0]=await (await api(path+'output')).blob();
      const report=await (await api('compare/'+selected+'/'+id+'/summary')).json();
      comparison=describeInputs(report,against,expected);
      // 第二版读取时第一版可能已被撤权。成对显示前重新核验两个已选任务。
      const latest=await Promise.all([id,selected].map(async key=>await (await api(key)).json()));
      if(!latest.every((item,i)=>comparable(item) && item.version===[expected,against][i] &&
          item.selected===[data,other][i].selected && item.archived===[data,other][i].archived &&
          item.stale===[data,other][i].stale)) throw Error('changed');
    }
    if(epoch!==menuEpoch) return;
    for(let i=0;i<figures.length;i++) {
      const f=figures[i];
      f.caption(!!other);
      if(blobs[i]) await f.show(blobs[i],i===0 && other?other.output:data[f.id],epoch);
      if(epoch!==menuEpoch) return;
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
      $('hint').textContent='点击版本号查看详情。仅核对已存记录，两侧同为空值也算一致。未验证实际机位或生成质量。';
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
    if(epoch!==menuEpoch) return;
    clear();
    attempt.replaceChildren();
    if (error?.message==='different input') {
      status.textContent='两版原图字节不同，不能并排对照。请刷新回到当前任务。';
      return;
    }
    status.textContent='未能验证授权、文件或尝试状态。请刷新后核对，系统不会自动重试。';
  } finally {
    if (active===epoch) {
      actions.forEach(a=>a.disabled=false);
      active=null;
    }
  }
}
peer.onchange=()=>load('compare');
slot.onchange=()=>load('latest');
attempt.onchange=()=>load('select');
$('refresh').onclick=()=>load('latest');
retry.onclick=()=>load('retry');
window.addEventListener('pagehide',()=>{
  active=null;
  clear();
  attempt.replaceChildren();
  status.textContent='';
});
window.addEventListener('pageshow',e=>{if(e.persisted) load('latest')});
load('latest');
