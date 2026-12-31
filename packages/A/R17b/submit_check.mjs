import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const [port,width]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port;
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
try {
  const page=await browser.newPage({viewport:{width:Number(width),height:820},serviceWorkers:'block'});
  const $=id=>page.locator('#'+id);
  const errors=[];
  let posts=0;
  page.on('pageerror',e=>errors.push(e.name));
  page.setDefaultTimeout(11000);
  await page.route('**/*',r=>{
    const {pathname,origin:site}=new URL(r.request().url());
    if(site!==origin) {errors.push('external');return r.abort();}
    if(r.request().method()==='POST') {
      if(pathname!=='/api/studio/submit') {errors.push('write');return r.abort();}
      posts++;
    }
    return r.continue();
  });
  await page.addInitScript(()=>{
    const request=window.fetch.bind(window),now=Date.now.bind(Date);
    window.offset=0;
    Date.now=()=>now()+window.offset;
    window.fetch=async(path,opts)=>{
      const send=path==='/api/studio/submit';
      const check=/^\/api\/\d+$/.test(path);
      if(path.startsWith('/api/studio/source?')) {
        const response=await request(path,opts);
        if(response.ok) window.project=(await response.clone().json()).lookup_project;
        return response;
      }
      if(!send&&!check) return request(path,opts);
      if(send && window.mode==='revoke') opts.headers['X-Fixture']='revoke';
      const response=await request(path,opts);
      if(!response.ok) return response;
      const data=await response.json();
      // 只替换模拟任务的响应，不重试任务，不修改服务端记录。
      const status=window.mode.split('-')[0];
      if(status==='failed'||status==='running') {
        if(send) {
          data.status=status;
          delete data.can_save;
          if(status==='running') {data.attempt=2;data.project=window.project;}
          else delete data.attempt;
        } else {
          data.attempts=[{number:1,status:'failed',error:'OUT_OF_MEMORY',late:1},
            {number:2,status,error:status==='failed'?'OUT_OF_MEMORY':null,late:0}];
          data.selected=2;
          data.effective=null;
          data.retryable=status==='failed';
          if(window.mode!=='failed-output') data.output=null;
          if(window.mode!=='failed-digest') data.output_sha256=null;
          if(window.mode==='failed-prior') data.attempts[0].status='succeeded';
          if(window.mode==='failed-order') data.attempts[0].number=2;
          if(window.mode==='failed-late') data.attempts[0].late=-1;
          if(window.mode==='failed-flag') data.retryable='false';
          if(window.mode==='running-retry') data.retryable=true;
          if(window.mode==='running-late') data.attempts[1].late=1;
        }
      }
      if(send) window.last=data;
      if(check) {
        if(window.mode==='mismatch') data.run='run_'+'0'.repeat(24);
        if(window.mode==='missing-digest') delete data.original_sha256;
        if(window.mode==='wrong-digest') {
          const value=data.original_sha256;
          data.original_sha256=(value.startsWith('0')?'1':'0')+value.slice(1);
        }
        if(window.mode==='wrong-effective') data.effective=null;
        if(window.mode==='missing-result') delete data.output_sha256;
        if(window.mode==='wrong-result') data.output_sha256='unknown';
        if(window.mode==='zero-width') data.output.width=0;
        if(window.mode==='retryable') data.retryable=true;
        if(window.mode==='wrong-selected') data.selected++;
        if(window.mode==='wrong-host') data.host=data.host==='rhino'?'sketchup':'rhino';
        if(window.mode==='wrong-projection') data.projection=data.projection==='perspective'?'orthographic':'perspective';
        if(window.mode==='missing-host') delete data.host;
        if(window.mode==='version-slot') data.version='a'.repeat(64);
      }
      if((send && window.mode==='submit') || (check && window.mode==='verify')) {
        window.signalSeen=opts.signal;
        await new Promise(resolve=>{window.resume=resolve;});
      }
      const headers=new Headers(response.headers);
      if(check && window.mode==='missing-expiry') headers.delete('X-Preview-Expires-Ms');
      if(check && window.mode==='missing-remaining') headers.delete('X-Preview-Remaining-Ms');
      return Response.json(data,{headers});
    };
  });
  async function ready() {
    await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    await $('image').waitFor();
    assert(await $('reload').isEnabled());
  }
  async function submit(mode) {
    await page.evaluate(m=>{window.mode=m;if(m==='submit'||m==='verify') window.resume=null;},mode);
    await $('confirm').check();
    await $('submit').click();
    if(mode==='submit'||mode==='verify') await page.waitForFunction(()=>!!window.resume);
  }
  const show=()=>page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
  const hide=()=>page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
  const resume=()=>page.evaluate(async()=>{
    window.resume();
    await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
  });
  const exposed=async()=>{
    await $('revision').waitFor();
    assert(await $('open').isVisible());
    assert(await $('open').getAttribute('href'));
    assert.equal(await $('open').textContent(),'查看原图与校样');
  };
  const revoked=async()=>{
    const slot=await page.evaluate(()=>window.last.slot);
    const denied=await page.evaluate(async n=>(await fetch('/api/'+n,{
      headers:{'X-Preview':location.hash.slice(1)},cache:'no-store'
    })).status,slot);
    assert.equal(denied,409);
  };
  const closed=async()=>{
    for(const id of ['revision','open','recovery','reopen','stopSubmit']) assert(await $(id).isHidden(),id);
    assert.equal(await $('open').getAttribute('href'),null);
    assert(await $('submit').isDisabled());
    assert(await $('reload').isEnabled());
    assert.equal(await $('confirm').isChecked(),false);
  };
  const unknown=async()=>{
    await page.getByText(/提交结果未确认/).waitFor();
    assert.match(await $('note').textContent(),/已有任务.*不会自动重试.*未建任务.*新建/);
    await closed();
    assert(await $('image').isHidden());
    assert.equal(await $('sha').textContent(),'');
  };
  const reload=async()=>{
    await $('reload').click();
    await $('image').waitFor();
    await closed();
  };
  await ready();
  for(const stage of ['submit','verify']) {
    await submit(stage);
    assert(await $('stopSubmit').isVisible());
    assert(await $('reload').isDisabled());
    await hide();
    await show();
    await $('image').waitFor();
    await resume();
    await closed();
    assert(await page.evaluate(()=>window.signalSeen.aborted));
    console.log('PASS',width,stage,'pagehide and restore, stale completion ignored');

    await submit(stage);
    const count=posts;
    await $('stopSubmit').focus();
    await page.keyboard.press('Enter');
    await unknown();
    assert(await page.evaluate(()=>document.activeElement.id==='reload' && window.signalSeen.aborted));
    await reload();
    await submit('normal');
    await exposed();
    assert((await $('note').textContent()).includes('已有任务'));
    const message=await $('note').textContent();
    await resume();
    assert.equal(await $('note').textContent(),message);
    assert.equal(posts,count+1);
    await reload();
    console.log('PASS',width,stage,'keyboard stop, explicit resubmit and late success');

    await submit(stage);
    await page.evaluate(()=>window.offset+=31000);
    await resume();
    await unknown();
    assert((await $('note').textContent()).includes('超时'));
    await reload();
    console.log('PASS',width,stage,'delayed timer cannot extend deadline');
  }
  const conflicts=['mismatch','missing-digest','wrong-digest','wrong-effective','wrong-selected',
    'missing-result','wrong-result','zero-width','retryable',
    'failed-output','failed-digest','failed-prior','failed-order','failed-late','failed-flag',
    'running-retry','running-late',
    'wrong-host','wrong-projection','missing-host','version-slot','missing-expiry','missing-remaining'];
  for(const mode of conflicts) {
    const before=posts;
    await submit(mode);
    await unknown();
    await reload();
    assert.equal(posts,before+1);
    console.log('PASS',width,mode,'rejected without automatic resubmission');
  }
  for(const mode of ['failed-ok','running-ok']) {
    const before=posts;
    await submit(mode);
    await $('open').waitFor();
    assert(await $('revision').isHidden());
    assert.equal(await $('recovery').isVisible(),mode==='running-ok');
    assert.equal(await $('open').textContent(),mode==='failed-ok'?'查看原图与失败原因':'查看原图与任务状态');
    assert(await $('open').getAttribute('href'));
    assert.equal(posts,before+1);
    await reload();
    console.log('PASS',width,mode,'preview only');
  }
  // 先后查看失败和执行中的任务，下一次成功不能沿用之前的说明。
  await submit('normal');
  await exposed();
  await reload();
  await submit('revoke');
  await unknown();
  await revoked();
  assert.equal(posts,12+conflicts.length);
  console.log('PASS',width,'actual revocation before delivery, preview 409, no stale controls');
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
