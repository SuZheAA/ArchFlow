import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const [port,host]=process.argv.slice(2);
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
      errors.push('external or write');
      return r.abort();
    });
    await page.goto(origin+'/measure#'+process.env.PREVIEW_TOKEN);
    await page.waitForSelector('fieldset:enabled');
    assert.equal(page.url(),origin+'/measure');
    assert.equal(await page.textContent('#host'),host);
    assert.ok(await page.isDisabled('#save'));
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const canvas=page.locator('#image');
    for (let view=0;view<2;view++) {
      await page.selectOption('#view',{index:view});
      assert.equal(await page.locator('#point option').count(),4);
      const size=await canvas.boundingBox();
      for (let i=0;i<3;i++) {
        await page.selectOption('#point',{index:i});
        await canvas.click({position:{x:size.width*(.4+i*.1),y:size.height*.5}});
        const x=parseFloat(await page.textContent('#xy'));
        assert.ok(Number.isFinite(x));
        await canvas.press('ArrowRight');
        assert.ok(Math.abs(parseFloat(await page.textContent('#xy'))-x-.25)<.011);
        await page.click('#plus');
        await page.click('#fit');
      }
      await page.selectOption('#point',{index:3});
      await page.click('#unknown');
    }
    await page.check('#confirm');
    assert.ok(await page.isEnabled('#save'));
    await page.click('#clear');
    assert.ok(await page.isDisabled('#save'));
    await page.click('#unknown');
    assert.ok(!await page.isChecked('#confirm'));
    await page.check('#confirm');
    const pending=page.waitForEvent('download');
    await page.click('#save');
    const download=await pending;
    let text='';
    for await (const chunk of await download.createReadStream()) text+=chunk;
    const result=JSON.parse(text);
    assert.equal(result.views.length,2);
    for (const view of result.views) {
      assert.equal(view.points.length,4);
      assert.equal(view.points[3],null);
      assert.ok(view.points.slice(0,3).every(p=>Array.isArray(p)));
    }
    console.log(text);
    await page.route('**/api/points/info',r=>r.fulfill({status:409}));
    await page.check('#confirm');
    await page.click('#save');
    await page.waitForFunction(()=>document.querySelector('#image').width===1);
    assert.ok(await page.isDisabled('#save'));
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally { await browser.close(); }
