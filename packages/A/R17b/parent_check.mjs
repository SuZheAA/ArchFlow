import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
try {
  const page=await browser.newPage({viewport:{width:1280,height:900},serviceWorkers:'block'});
  page.setDefaultTimeout(10000);
  const errors=[];
  const $=id=>page.locator('#'+id);
  let posts=0;
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',r=>{
    const req=r.request();
    if(req.url().startsWith(origin+'/')) {
      if(req.method()==='GET') return r.continue();
      if(req.method()==='POST' && req.url()===origin+'/api/studio/submit') {
        posts++;
        return r.continue();
      }
    }
    errors.push('unexpected request');
    return r.abort();
  });
  await page.addInitScript(()=>{
    const request=window.fetch.bind(window);
    window.fetch=async(path,opts)=>{
      if(path==='/api/studio/submit') {
        window.sent=true;
        if(window.mode==='revoke') opts.headers['X-Fixture']='revoke';
      }
      const response=await request(path,opts);
      if(!window.mode || !path.startsWith('/api/studio/source?')) return response;
      const stage=window.sent?'after':'before';
      if(window.mode==='revoke') window.denied=response.status;
      if(!response.ok || (window.mode!=='removed' && stage!==window.stage)) return response;
      const data=await response.json(),headers=new Headers(response.headers);
      // 每次读取都返回同样的异常，不能只靠两次响应相同来放行。
      if(window.mode==='empty-id') data.parents[0].version='';
      if(window.mode==='array-id') data.parents[0].version=[data.parents[0].version];
      if(window.mode==='duplicate') data.parents.push({...data.parents[0],seed:1});
      if(window.mode==='bad-list') data.parents=null;
      if(window.mode==='fraction') data.parents[0].seed=0.5;
      if(window.mode==='negative') data.parents[0].seed=-1;
      if(window.mode==='overflow') data.parents[0].seed=4294967296;
      if(window.mode==='removed') delete data.parents;
      if(window.mode==='changed') data.parents[0].seed++;
      if(window.mode==='expired') headers.set('X-Source-Expires-Ms','1');
      if(window.mode==='missing') headers.delete('X-Source-Expires-Ms');
      if(window.mode==='stop') await new Promise(resolve=>{window.resume=resolve;});
      return Response.json(data,{headers});
    };
  });
  async function attempt(mode,stage) {
    await page.goto('about:blank');
    await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    await $('image').waitFor();
    await page.evaluate(([mode,stage])=>{
      window.mode=mode;
      window.stage=stage;
      window.sent=false;
      window.resume=null;
    },[mode,stage]);
    if(mode==='removed') {
      await $('reload').click();
      await $('image').waitFor();
    }
    await $('seed').fill('42');
    await $('confirm').check();
    const before=posts;
    await $('submit').click();
    if(mode==='stop') {
      await page.waitForFunction(()=>window.resume || !document.getElementById('reload').disabled);
      if(await page.evaluate(()=>!!window.resume)) {
        await $('stopSubmit').click();
        await page.waitForFunction(()=>!document.getElementById('reload').disabled);
        await page.evaluate(async()=>{
          window.resume();
          await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
        });
      } else errors.push(stage+' missing wait');
    }
    await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    if(mode==='normal' || mode==='removed') {
      assert.equal(posts-before,1);
      assert(await $('revision').isVisible() && await $('open').isVisible());
      if(await $('parent').locator('option').count()!==(mode==='normal'?2:1)) errors.push(mode+' list');
      return;
    }
    const message=stage==='before'?'尚未提交':'提交结果未确认';
    if(posts-before!==(stage==='before'?0:1) || !(await $('note').textContent()).includes(message)
       || await $('revision').isVisible() || await $('open').getAttribute('href')!==null
       || await $('image').isVisible() || await $('confirm').isChecked() || await $('submit').isEnabled())
      errors.push(stage+' '+mode);
    if(mode==='revoke' && await page.evaluate(()=>window.denied)!==409) errors.push('no denial');
  }
  await attempt('normal');
  const submitted=posts;
  for(const mode of ['empty-id','array-id','duplicate','bad-list','fraction','negative','overflow']) {
    await page.evaluate(value=>{window.mode=value;window.stage='before';window.sent=false;},mode);
    await $('reload').click();
    await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    assert(!await $('image').isVisible() && !await $('revision').isVisible(),mode);
    assert(!await $('confirm').isChecked() && !await $('submit').isEnabled(),mode);
    assert.equal(await $('parent').locator('option').count(),1);
    assert.equal(posts,submitted);
  }
  await page.evaluate(()=>{window.mode='';});
  await $('reload').click();
  await $('image').waitFor();
  assert(!await $('confirm').isChecked() && !await $('submit').isEnabled());
  console.log('PASS invalid parent lists refused, clean reload requires confirmation');
  await attempt('removed');
  for(const stage of ['before','after']) {
    for(const mode of ['changed','expired','missing','stop']) await attempt(mode,stage);
    await page.setViewportSize({width:390,height:850});
  }
  await attempt('revoke','after');
  assert.deepEqual(errors,[]);
  console.log('PASS explicit parents, refresh, pre/post checks, late reads and actual revocation');
} finally {await browser.close();}
