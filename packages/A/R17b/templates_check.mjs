import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const [port]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port;
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for (const width of [1280,390]) {
    const page=await browser.newPage({viewport:{width,height:900}});
    const errors=[];
    page.setDefaultTimeout(15000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*', r=>{
      const url=r.request().url();
      if(url.startsWith('blob:') || (url.startsWith(origin+'/') && r.request().method()==='GET')) return r.continue();
      if(url===origin+'/api/studio/submit' && r.request().method()==='POST') return r.continue();
      errors.push('external or unexpected write');
      return r.abort();
    });
    const $=s=>page.locator(s);
    await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    await $('#image').waitFor();
    const host=await $('#host').textContent();
    assert.deepEqual(await $('#source option').allTextContents(),
      ['视图 1 · 提示 v1','视图 1 · 提示 v2','视图 2 · 提示 v1']);
    const first=await $('#prompt').textContent();
    const image=await $('#sha').textContent();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#seed').fill('71');
    await $('#confirm').check();
    await $('#source').selectOption('2');
    await $('#image').waitFor();
    assert.equal(await $('#seed').inputValue(),'42');
    assert.equal(await $('#sha').textContent(),image);
    assert.notEqual(await $('#prompt').textContent(),first);
    assert((await $('#meta').textContent()).includes('提示 v2'));
    assert(!await $('#confirm').isChecked() && await $('#submit').isDisabled());
    await $('#confirm').check();
    await $('#submit').click();
    await $('#revision').waitFor();
    await $('#comment').fill('新版评语');
    await $('#source').selectOption('0');
    await $('#image').waitFor();
    assert.equal(await $('#prompt').textContent(),first);
    assert(await $('#open').isHidden());
    assert.equal(await $('#comment').inputValue(),'');
    await $('#confirm').check();
    await $('#submit').click();
    await $('#revision').waitFor();
    assert.equal(await $('#parent option').count(),1);
    assert.equal(await $('#comment').inputValue(),'');
    await page.route(origin+'/api/studio/source?index=2',async route=>{
      const response=await route.fetch();
      const json=await response.json();
      json.version=1;
      await route.fulfill({response,json});
    });
    await $('#source').selectOption('2');
    await page.waitForFunction(()=>document.querySelector('#note').textContent.includes('无法核对'));
    assert(await $('#submit').isDisabled() && await $('#image').isHidden());
    assert.equal(await $('#prompt').textContent(),'');
    assert.equal(await $('#sha').textContent(),'');
    assert(await $('#revision').isHidden());
    assert.deepEqual(errors,[]);
    console.log('PASS',host,width,'versions, prompt, seed, consent, notes, mismatched response');
    await page.close();
  }
} finally {await browser.close()}
