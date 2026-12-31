import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const marker=process.env.AF_LOCATE_RECORD, version=process.env.AF_LOCATE_EXPECT;
const width=process.env.AF_LOCATE_CASE==='RH-P'?1280:390;
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
try {
  const context=await browser.newContext({viewport:{width,height:870},serviceWorkers:'block'});
  const page=await context.newPage(), posts=[], errors=[];
  const $=id=>page.locator('#'+id);
  page.setDefaultTimeout(14000);
  context.on('page',p=>p.on('pageerror',e=>errors.push(e.name)));
  page.on('pageerror',e=>errors.push(e.name));
  await context.route('**/*',r=>{
    const req=r.request(), url=req.url();
    if(req.method()==='GET' && (url.startsWith(origin+'/') || url.startsWith('blob:')))
      return r.continue();
    if(req.method()==='POST' && [origin+'/api/studio/locate/0',origin+'/api/studio/submit'].includes(url)) {
      posts.push(url.split('/studio/')[1]);
      return r.continue();
    }
    errors.push('unexpected request');
    return r.abort();
  });
  await page.addInitScript(()=>{
    const real=window.fetch.bind(window);
    window.fetch=async(path,opts)=>{
      const response=await real(path,opts);
      if(response.ok && window.limitCase) {
        const headers=new Headers(response.headers);
        const expiry=String(window.limitEnd);
        if(window.limitCase==='source' && path.startsWith('/api/studio/source?'))
          headers.set('X-Source-Expires-Ms',expiry);
        else if(window.limitCase==='receipt' && path==='/api/studio/locate/0')
          headers.set('X-Receipt-Expires-Ms',expiry);
        else if(window.limitCase==='panel' && /^\/api\/\d+$/.test(path)) {
          headers.set('X-Preview-Expires-Ms',String(window.limitEnd+3600000));
          headers.set('X-Preview-Remaining-Ms','120000');
        } else return response;
        return new Response(await response.text(),{headers});
      }
      if(!response.ok || !window.mode) return response;
      if(window.mode==='expire' && path==='/api/studio/locate/0') {
        const headers=new Headers(response.headers);
        headers.set('X-Receipt-Expires-Ms','1');
        return new Response(await response.text(),{headers});
      }
      if(/^\/api\/\d+$/.test(path)) {
        const read=response.json.bind(response);
        response.json=async()=>{
          const data=await read();
          if(window.mode==='different') data.run='run_'+'0'.repeat(24);
          else if(window.mode==='output') delete data.output_sha256;
          else if(window.mode==='status') data.attempts.at(-1).status='failed';
          else if(window.mode==='template') data.brief_version++;
          else if(window.mode==='string') data.brief_version=String(data.brief_version);
          else if(window.mode==='missing') delete data.brief_version;
          else if(window.mode==='host') data.host=data.host==='rhino'?'sketchup':'rhino';
          else if(window.mode==='projection') data.projection=data.projection==='perspective'?'orthographic':'perspective';
          else await new Promise(resolve=>{window.release=resolve;});
          return data;
        };
      }
      return response;
    };
  });
  async function fill(code=marker) {
    await $('image').waitFor();
    await $('locatePanel').locator('summary').click();
    await $('locateCode').fill(code);
    await $('locateDecision').selectOption('revise');
    await $('locateReason').fill('测试构图');
    await $('locateComment').fill('仅模拟回放');
  }
  const fits=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
  await fill(marker+'|extra');
  await $('locate').click();
  assert.match(await $('locateStatus').textContent(),/核对定位行/);
  assert.equal(posts.length,0);
  await $('locateCode').fill(marker);
  await $('locate').click();
  await $('located').waitFor();
  assert((await $('locateStatus').textContent()).includes(version));
  assert.equal(await $('locateComment').inputValue(),'');
  assert.deepEqual(posts,['locate/0']);
  await fits();
  const [other]=await Promise.all([page.waitForEvent('popup'),$('located').click()]);
  await other.locator('#output img').waitFor();
  assert((await other.locator('#version').textContent())===version);
  assert(await other.locator('#retry').isHidden());
  await other.close();
  console.log('PASS',width,'exact decision after restart, read-only reopen');
  for(const mode of ['different','output','status','template','string','missing','host','projection','expire','stop','leave']) {
    await $('reload').click();
    await fill();
    await page.evaluate(mode=>{window.mode=mode;window.release=null;},mode);
    const count=posts.length;
    await $('locate').click();
    if(['stop','leave'].includes(mode)) {
      await page.waitForFunction(()=>!!window.release);
      if(mode==='stop') await $('stopLocate').click();
      else await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide')));
      await page.evaluate(async()=>{
        window.release();
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      });
    }
    await $('image').waitFor({state:'hidden'});
    if(mode!=='leave') assert.match(await $('note').textContent(),/没有提交任务/);
    assert.equal(await $('located').getAttribute('href'),null);
    assert.equal(await $('locateReason').inputValue(),'');
    assert(await $('revision').isHidden() && await $('submit').isDisabled());
    assert.deepEqual(posts.slice(count),['locate/0']);
    await page.evaluate(()=>{window.mode=null;});
    console.log('PASS',width,mode,'no stale version or repeat query');
  }
  // 只在测试标签页缩短三种显示期限。模拟恢复焦点和系统时钟回拨。
  const stale=[];
  for(const kind of ['source','receipt','panel']) {
    await page.evaluate(kind=>{
      window.limitCase=kind;
      window.limitEnd=Date.now()+120000;
    },kind);
    await $('reload').click();
    await fill();
    const count=posts.length;
    await $('locate').click();
    await $('located').waitFor();
    assert((await $('locateStatus').textContent()).includes(version));
    await page.evaluate(kind=>{
      const now=Date.now;
      const tick=performance.now.bind(performance);
      try {
        Date.now=()=>now()+(kind==='panel'?-180000:180000);
        if(kind==='panel') performance.now=()=>tick()+180000;
        if(kind==='receipt') document.dispatchEvent(new Event('visibilitychange'));
        else window.dispatchEvent(new Event('focus'));
      } finally {
        Date.now=now;
        delete performance.now;
        window.limitCase=null;
      }
    },kind);
    const clean=await $('image').isHidden() && !await $('image').getAttribute('src') &&
      await $('located').isHidden() && !await $('located').getAttribute('href') &&
      !await $('locateStatus').textContent() && !await $('prompt').textContent() &&
      await $('confirm').isDisabled() && await $('submit').isDisabled() &&
      await $('reload').isEnabled();
    if(!clean) stale.push(kind);
    assert.deepEqual(posts.slice(count),['locate/0']);
    console.log(clean?'PASS':'STALE',width,kind,'after lookup deadline');
  }
  assert.deepEqual(stale,[]);
  // 单独核对重新打开原有模拟任务后，定位行是否精确绑定父版。
  await $('reload').click();
  await $('image').waitFor();
  await $('seed').fill('0');
  await $('confirm').check();
  await $('submit').click();
  await $('revision').waitFor();
  await $('recordPanel').locator('summary').click();
  assert((await $('recordCode').inputValue()).endsWith('|-'));
  await $('parent').selectOption({index:1});
  const expected=width===1280?marker:marker.slice(0,-64)+version;
  assert((await $('recordCode').inputValue())===expected);
  assert(await $('locatePanel').isHidden());
  await fits();
  assert.deepEqual(errors,[]);
  assert.deepEqual(posts,[...Array(15).fill('locate/0'),'submit']);
  console.log('PASS',width,'explicit parent changes local marker, no external requests');
} finally {await browser.close();}
