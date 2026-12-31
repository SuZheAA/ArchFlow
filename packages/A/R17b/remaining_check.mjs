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
      const request=r.request();
      const url=request.url();
      if(request.method()==='GET' && (url.startsWith('blob:') || url.startsWith(origin+'/')) &&
         !/[?&]index=(0|2)(&|$)/.test(url)) return r.continue();
      if(request.method()==='POST' && url===origin+'/api/studio/submit') return r.continue();
      errors.push('unexpected request');
      return r.abort();
    });
    const $=s=>page.locator(s);
    await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    await $('#image').waitFor();
    assert.deepEqual(await $('#source option').allTextContents(),['视图 2 · 提示 v1']);
    assert.equal(await $('#source').inputValue(),'1');
    assert((await $('#host').textContent()).includes('平行'));
    assert(await $('#submit').isDisabled());
    await $('#confirm').check();
    await $('#submit').click();
    await $('#revision').waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    assert.deepEqual(errors,[]);
    console.log('PASS',await $('#host').textContent(),width,'only remaining source, stable index, no revoked requests');
    await page.close();
  }
} finally {await browser.close()}
