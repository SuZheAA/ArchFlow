// 合成辅助响应只在测试页内产生。宿主格式、授权复查与普通边缘使用一次性测试库。
import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';
const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
const actions=['lengths','sdxl-draft','sdxl-inputs','sdxl-canny'];
const buttons=['measureLengths','checkPlan','checkInputs','checkControl'];
const results=['lengthTable','planResult','cpuDetails','controlDetails'];
const errors=[];
const read=(page,path,extra={})=>page.request.get(origin+'/api/studio/'+path,{
  maxRedirects:0,headers:{'X-Preview':process.env.PREVIEW_TOKEN,...extra}
});
const revoke=async(page,kind,index)=>{
  const path='source?index='+index;
  assert.equal((await read(page,path)).status(),200);
  assert.equal((await read(page,'sources',{'X-Fixture':kind})).status(),200);
  assert.equal((await read(page,path)).status(),409);
};
async function create(width=1280,index="0"){
  const page=await browser.newPage({viewport:{width,height:850},serviceWorkers:'block'});
  page.setDefaultTimeout(12000);
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',r=>{
    const req=r.request();
    if(req.method()==='GET' && (req.url().startsWith(origin+'/')||req.url().startsWith('blob:')))
      return r.continue();
    if(req.method()==='POST' && req.url()===origin+'/api/studio/edges') return r.continue();
    errors.push('unexpected request');
    return r.abort();
  });
  await page.addInitScript(actions=>{
    const api=window.fetch;
    const node=id=>document.getElementById(id);
    const value=id=>node(id).textContent;
    const hash=c=>c.repeat(64);
    async function receipt(record) {
      const raw=JSON.stringify(record,Object.keys(record).sort());
      const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(raw));
      return {...record,receipt_sha256:Array.from(new Uint8Array(digest),n=>n.toString(16).padStart(2,'0')).join('')};
    }
    window.calls=[];
    window.fetch=async function(url,init){
      const path=new URL(url,location.href).pathname.split('/').at(-1);
      if(path==='source'){
        const response=await api(url,init);
        if(!response.ok) return response;
        const data=await response.json();
        const flags={length_preview:true,draft_preview:true,input_preview:true,canny_preview:true};
        const headers=new Headers(response.headers);
        if(window.testExpiry) headers.set('X-Source-Expires-Ms',window.testExpiry);
        return new Response(JSON.stringify({...data,...flags}),{headers});
      }
      if(path==='edges'){
        const res=await api(url,init);
        window.pixels=Number(res.headers.get('x-edge-pixels'));
        return res;
      }
      if(!actions.includes(path)) return api(url,init);
      window.calls.push(path);
      const i=actions.indexOf(path);
      const {configuration,source,seed,strength,low,high,edge_sha256,input_receipt_sha256}=JSON.parse(init.body);
      let data={source,configuration};
      if(i===0){
        const fields=['subject','site','view','camera','materials','light','weather','style'];
        data.report={stage:'length_preview',revision:'462165984030d82259a11f4367a4eed129e94a7b',
          limit:77,tokenizers:['tokenizer','tokenizer_2'],negative:null,
          prefixes:fields.map((field,n)=>({field,counts:[2+n,3+n]}))};
      }else if(i===1){
        const settings=Object.entries({seed,steps:20,strength,guidance_scale:5})
          .map(([name,value])=>({name,value,source:['strength','seed'].includes(name)?'explicit':'default'}));
        Object.assign(data,{seed,stage:'sdxl_draft',options:{strength},executable:false,settings,
          original_sha256:value('sha'),counts:[10,11],draft_sha256:hash('a'),request_sha256:hash('b')});
      }else{
        const common={executable:false,inference:false,draft_sha256:hash('a'),
          tensor_sha256:hash('c'),classifier_free_guidance:true};
        data.record=await receipt(i===2?{...common,stage:'sdxl_inputs_verified',seed,request_sha256:hash('b'),
          original_sha256:value('sha'),requested_steps:20,effective_steps:Math.floor(strength*20),
          normalized_sha256:hash('d'),preprocessing_sha256:hash('e')}:
          {...common,stage:'sdxl_canny_verified',low,high,edge_sha256,input_receipt_sha256,
            edge_pixels:window.pixels,control_receipt_sha256:hash('f'),extraction_sha256:hash('a')});
      }
      const response=Response.json(data);
      if(window.hold===path){
        window.hold=null;
        const json=response.json.bind(response);
        response.json=async()=>{
          const body=await json();
          await new Promise(resolve=>{window.release=resolve;});
          return body;
        };
      }
      return response;
    };
  },actions);
  await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
  const $=id=>page.locator('#'+id);
  const ready=async()=>{
    await $('image').waitFor();
    assert(await $('confirm').isEnabled());
    assert(await $('reload').isEnabled());
  };
  if(index!=='0') {
    await page.waitForFunction(()=>!document.getElementById('source').disabled);
    await $('source').selectOption(index);
  }
  await ready();
  const host=await $('host').textContent();
  const run=async i=>{
    await $(buttons[i]).click();
    await $(results[i]).waitFor();
  };
  const prepare=async(i,index)=>{
    if(await $('source').inputValue()!==index) await $('source').selectOption(index);
    else if(await $('image').isHidden()) await $('reload').click();
    await ready();
    for(const id of [i?'planPanel':'lengthPanel',...(i===3?['edgePanel']:[])])
      if(!await $(id).evaluate(e=>e.open)) await page.locator('#'+id+' > summary').click();
    for(let j=1;j<i;j++) await run(j);
    if(i===3){
      await page.locator('#edges button').click();
      await $('edgeResult').waitFor();
    }
  };
  const pause=async(i,index)=>{
    await prepare(i,index);
    await page.evaluate(path=>{window.release=null;window.hold=path;},actions[i]);
    await $(buttons[i]).click();
    await page.waitForFunction(()=>!!window.release);
    assert(await $('reload').isDisabled() && await $(results[i]).isHidden());
  };
  const resume=async()=>page.evaluate(()=>window.release());
  return {page,$,host,ready,run,prepare,pause,resume};
}
try {
  async function cleared(page,$,reason){
    await page.waitForFunction(s=>new RegExp(s).test(document.getElementById('note').textContent),reason);
    for(const id of [...results,'image','edgeResult','stopAux']) assert(await $(id).isHidden(),id);
    assert(await $('confirm').isDisabled() && await $('submit').isDisabled());
    assert(await $('reload').isEnabled());
    for(const id of ['prompt','edgeHash','controlDigest','cpuDigest','planDigest','lengthRows'])
      assert.equal(await $(id).textContent(),'');
    for(const id of ['savedPlan','savedControl']) assert.equal(await $(id).inputValue(),'');
    for(const id of ['image','edgeImage']) assert.equal(await $(id).getAttribute('src'),null);
  }
  const {page,$,host,pause,ready,run,prepare,resume}=await create(390);
  for(const i of [0,1,2,3]){
    await prepare(i,'0');
    await run(i);
    assert(await $('stopAux').isHidden());
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await pause(i,'0');
    await $('stopAux').press('Enter');
    await cleared(page,$,'已停止等待');
    assert(await $('reload').evaluate(e=>document.activeElement===e));
    await $('source').selectOption('1');
    await ready();
    await resume();
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r()))));
    assert.match(await $('host').textContent(),/平行/);
    assert(await $(results[i]).isHidden());
    console.log('PASS',host,actions[i],'success, cancel, switch, late body ignored');
  }
  // 每轮从视图 1 切回 0，确保整次核对都使用同一个到期时间。
  for(const i of [0,1,2,3]){
    await page.evaluate(()=>{window.testExpiry=String(Date.now()+120000);});
    await pause(i,'0');
    await page.evaluate(()=>{
      const now=Date.now;
      try {
        Date.now=()=>Number(window.testExpiry)+1;
        window.dispatchEvent(new Event('focus'));
      } finally {
        Date.now=now;
        delete window.testExpiry;
      }
    });
    await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    await cleared(page,$,'显示授权已到期');
    await $('source').selectOption('1');
    await ready();
    const before=await $('note').textContent();
    await resume();
    await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
    assert.equal(await $('note').textContent(),before);
    assert.match(await $('host').textContent(),/平行/);
    assert(await $(results[i]).isHidden());
    console.log('PASS',host,actions[i],'expired while waiting, reason retained, late body ignored');
  }
  await pause(1,'0');
  await page.evaluate(()=>{
    window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
    window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));
  });
  await ready();
  await resume();
  assert(await $('planResult').isHidden() && await $('stopAux').isHidden());
  console.log('PASS',host,'pagehide, restored');
  await pause(2,'0');
  await page.evaluate(()=>{
    const now=Date.now;
    Date.now=()=>now()+31000;
    window.resetClock=()=>{Date.now=now;};
  });
  await resume();
  await cleared(page,$,'超时');
  await page.evaluate(()=>window.resetClock());
  console.log('PASS',host,'delayed timer rejected');
  await page.close();
  for(const [kind,index,indices] of [['parent','0',[0,2]],['original','2',[1,3]]]){
    const sessions=[];
    for(const i of indices){
      const session=await create(i>1?390:1280,index);
      sessions.push(session);
      await session.pause(i,index);
    }
    await revoke(sessions[0].page,kind,index);
    for(const [k,{page,$,host,resume,ready}] of sessions.entries()){
      const i=indices[k];
      await resume();
      await cleared(page,$,'失败|未能');
      console.log('PASS',host,actions[i],kind,'409 blocked');
      await $('source').selectOption('1');
      await ready();
      assert.match(await $('host').textContent(),/平行/);
      await page.close();
    }
  }
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
