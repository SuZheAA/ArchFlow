import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
const origin='http://127.0.0.1:'+process.argv[2];
try {
  for (const width of [1280,390]) {
    const page=await browser.newPage({viewport:{width,height:860}});
    const errors=[];
    page.on('pageerror',e=>errors.push(e.name));
    page.setDefaultTimeout(12000);
    await page.route('**/*',r=>{
      const url=r.request().url();
      if(r.request().method()==='GET' && (url.startsWith(origin+'/') || url.startsWith('blob:')))
        return r.continue();
      errors.push('unexpected request');
      return r.abort();
    });
    const $=s=>page.locator(s);
    const choices=() => $('#peer option').evaluateAll(opts=>opts.map(o=>o.value));
    await page.addInitScript(()=>{
      const decode=HTMLImageElement.prototype.decode;
      window.blocked=false;
      window.hold=false;
      HTMLImageElement.prototype.decode=async function(){
        await decode.call(this);
        if(this.closest('#output') && window.hold) {
          window.hold=false;
          await new Promise(resolve=>{window.release=resolve;window.blocked=true});
        }
      };
    });
    await page.clock.install();
    await page.goto(origin+'/#'+process.env.PREVIEW_TOKEN);
    await page.waitForFunction(()=>document.querySelector('#peer option[value="4"]'));
    assert.deepEqual(await choices(),['','2','3','4']);
    assert.match(await $('#menuStatus').textContent(),/排除 1 个原图/);
    assert.equal(await $('#slot option').count(),5);
    assert.equal(await $('img[src]').count(),2);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    // Hold the second decoder while the first image is ready, then deny the last read.
    for(const pair of [true,false]) {
      await page.evaluate(()=>{window.hold=true;window.blocked=false;});
      if(pair) await $('#peer').selectOption('3');
      else await $('#refresh').click();
      await page.waitForFunction(()=>window.blocked);
      assert.equal(await $('img:visible').count(),0);
      assert.equal(await $('#version').textContent(),'');
      let finalReads=0;
      await page.route(origin+'/api/0',r=>{
        finalReads++;
        return r.fulfill({status:409});
      },{times:1});
      await page.evaluate(()=>window.release());
      await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('未能验证'));
      assert.equal(finalReads,1);
      assert.equal(await $('img[src]').count(),0);
      assert.equal(await $('#differences').textContent(),'');
      await $('#refresh').click();
      await page.waitForFunction(()=>document.querySelector('#peer option[value="4"]'));
      assert.equal(await $('img:visible').count(),2);
    }
    console.log('PASS',width,'single and paired denial after decode, no early frame, refresh recovery');
    await $('#peer').selectOption('3');
    await $('#pairNote').waitFor();
    assert.match(await $('#hint').textContent(),/不同登记或父版/);
    assert.equal(await $('#peer').inputValue(),'3');
    await page.waitForFunction(()=>document.querySelector('#peer option[value="4"]'));
    assert.deepEqual(await choices(),['','3','2','4']);
    console.log('PASS',width,'same bytes selectable, wrong digest excluded, pair reverified');
    if (width===390) {
      const slow=origin+'/api/1';
      let received;
      const held=new Promise(resolve=>received=resolve);
      let release;
      const block=new Promise(resolve=>release=resolve);
      await page.route(slow,async r=>{
        received();
        await block;
        await r.fulfill({status:409}).catch(()=>{});
      },{times:1});
      await $('#refresh').click();
      await held;
      await page.clock.fastForward(30001);
      await page.waitForFunction(()=>document.querySelector('#menuStatus').textContent.includes('超时'));
      assert.deepEqual(await choices(),['']);
      assert.equal(await $('img[src]').count(),2);
      assert(await $('#refresh').isEnabled());
      // Response for a sibling has no digest, the following one is denied.
      await page.route(slow,async r=>{
        const response=await r.fetch();
        const json=await response.json();
        delete json.original_sha256;
        await r.fulfill({response,json});
      },{times:1});
      await page.route(origin+'/api/2',r=>r.fulfill({status:409}),{times:1});
      await $('#refresh').click();
      await page.waitForFunction(()=>document.querySelector('#peer option[value="4"]'));
      release();
      assert.deepEqual(await choices(),['','3','4']);
      assert.match(await $('#menuStatus').textContent(),/未能核对/);
      assert.equal(await $('#slot option[value="2"]').textContent(),'任务 3');
      assert.equal(await $('img[src]').count(),2);
      await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide')));
      assert.equal(await $('#menuStatus').textContent(),'');
      assert.deepEqual(await choices(),['']);
      assert.equal(await $('img[src]').count(),0);
      console.log('PASS timeout, late reply, missing digest, denied sibling, next eligible item, pagehide');
    }
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {await browser.close()}
