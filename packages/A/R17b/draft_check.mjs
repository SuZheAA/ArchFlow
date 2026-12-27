import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const [port]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port;
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for (const width of [320,1280]) {
    const page=await browser.newPage({viewport:{width,height:900}});
    const errors=[];
    page.setDefaultTimeout(14000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*', r=>{
      const url=r.request().url();
      if(url.startsWith('blob:') || (url.startsWith(origin+'/') && r.request().method()==='GET')) return r.continue();
      if(url===origin+'/api/studio/sdxl-draft'&&r.request().method()==='POST')return r.continue();
      errors.push('external or write');
      return r.abort();
    });
    const $=s=>page.locator(s);
    await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    await $('#image').waitFor();
    const host=await $('#host').textContent();
    const check=async()=>{
      const end=page.waitForResponse(r=>r.url()===origin+'/api/studio/sdxl-draft');
      await $('#checkPlan').click();
      await end;
      await $('#source').waitFor();
      await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    };
    await $('#planPanel summary').click();
    await check();
    await $('#planResult').waitFor();
    const first=await $('#planDigest').textContent();
    assert.equal(first.length,64);
    assert((await $('#planSettings').textContent()).includes('20（默认）'));
    assert((await $('#planStatus').textContent()).includes('77 / 77'));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#steps').fill('20');
    assert.equal(await $('#planDigest').textContent(),'');
    await $('#guidance').fill('0');
    await check();
    assert(!(await $('#planSettings').textContent()).includes('默认'));
    assert((await $('#planSettings').textContent()).includes('引导系数 0'));
    assert.notEqual(await $('#planDigest').textContent(),first);
    await $('#strength').fill('0.01');
    await check();
    assert((await $('#planStatus').textContent()).includes('不足'));
    assert(await $('#planResult').isHidden());
    await $('#seed').fill('15');
    assert(await $('#checkPlan').isDisabled());
    await $('#seed').fill('42');
    assert(await $('#checkPlan').isEnabled());
    await $('#source').selectOption('2');
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    assert.equal(await $('#steps').inputValue(),'');
    await check();
    assert((await $('#planStatus').textContent()).includes('超过'));
    assert(await $('#planResult').isHidden());
    await $('#source').selectOption('0');
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    await check();
    assert.equal(await $('#planDigest').textContent(),first);
    await page.route('**/api/studio/sdxl-draft',async r=>{
      const response=await r.fetch();
      const body=await response.json();
      body.settings[1].value=21;
      await r.fulfill({response,json:body});
    },{times:1});
    await check();
    assert(await $('#image').isHidden());
    assert.equal(await $('#planDigest').textContent(),'');
    await $('#reload').click();
    await $('#image').waitFor();
    assert(await $('#submit').isDisabled()&&!await $('#confirm').isChecked());
    assert.deepEqual(errors,[]);
    console.log('PASS',host,width,'defaults, overrides, too few steps, overflow, seed, mixed response, recovery');
    await page.close();
  }
}finally{await browser.close()}
