import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for (const width of [1280,390]) {
    const page=await browser.newPage({viewport:{width,height:900}});
    const errors=[];
    page.setDefaultTimeout(15000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',r=>{
      const req=r.request(), url=req.url();
      if(req.method()==='GET' && (url.startsWith('blob:') || url.startsWith(origin+'/'))) return r.continue();
      if(req.method()==='POST' && [origin+'/api/studio/submit',origin+'/api/studio/lengths'].includes(url))
        return r.continue();
      errors.push('unexpected request');
      return r.abort();
    });
    const $=s=>page.locator(s);
    const measure=async()=>{
      await $('#measureLengths').click();
      await $('#lengthTable').waitFor();
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    };
    await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    await $('#image').waitFor();
    const host=await $('#host').textContent();
    await $('#lengthPanel summary').click();
    await measure();
    assert((await $('#lengthStatus').textContent()).includes('全文在长度范围内'));
    assert(await $('#submit').isDisabled());
    await $('#source').selectOption('2');
    await $('#image').waitFor();
    assert(await $('#lengthTable').isHidden());
    assert.equal(await $('#lengthRows tr').count(),0);
    await $('#lengthPanel summary').click();
    await measure();
    assert((await $('#lengthStatus').textContent()).includes('第二套 78'));
    assert((await $('#lengthStatus').textContent()).includes('首次超限在风格段'));
    assert((await $('#lengthRows .excess').count())>0);
    await $('#confirm').check();
    await $('#submit').click();
    await $('#revision').waitFor();
    await $('#comment').fill('离线夹具复核');
    const endpoint=origin+'/api/studio/lengths';
    await page.route(endpoint,async route=>{
      const response=await route.fetch(), json=await response.json();
      json.source=0;
      await route.fulfill({response,json});
    });
    await $('#measureLengths').click();
    await page.waitForFunction(()=>document.querySelector('#note').textContent.includes('暂存取舍'));
    assert(await $('#image').isHidden() && await $('#lengthPanel').isHidden());
    assert.equal(await $('#lengthRows tr').count(),0);
    assert.equal(await $('#prompt').textContent(),'');
    assert(await $('#submit').isDisabled() && await $('#revision').isHidden());
    await page.unroute(endpoint);
    await $('#reload').click();
    await $('#image').waitFor();
    assert(!await $('#confirm').isChecked());
    await $('#confirm').check();
    await $('#submit').click();
    await $('#revision').waitFor();
    assert.equal(await $('#comment').inputValue(),'离线夹具复核');
    assert(!await $('#approve').isChecked());
    for(const header of ['X-Preprocess','X-Tokenizer']) for(const state of ['busy','stopped']) {
      await page.reload();
      await $('#image').waitFor();
      await $('#lengthPanel summary').click();
      let calls=0;
      await page.route(endpoint,route=>{
        calls++;
        return route.fulfill({status:503,body:'',headers:{[header]:state}});
      },{times:1});
      await $('#measureLengths').click();
      const message=header==='X-Tokenizer'?(state==='busy'?'分词器正忙':'分词进程异常'):
          (state==='busy'?'本机核对正忙':'预处理进程异常');
      await page.waitForFunction(text=>document.getElementById('note').textContent.includes(text),message);
      assert(await $('#image').isHidden());
      assert.equal(await $('#lengthRows tr').count(),0);
      await $('#reload').click();
      await $('#image').waitFor();
      assert.equal(await $('#measureLengths').isDisabled(),state==='stopped');
      assert.equal(calls,1);
    }
    assert.deepEqual(errors,[]);
    console.log('PASS',host,width,'tokenizer and worker busy and stopped, both counts, first overflow, reset, mixed response, draft recovery');
    await page.close();
  }
} finally {await browser.close()}
