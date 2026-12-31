import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
const origin='http://127.0.0.1:'+process.argv[2];
try {
  for(const width of [1280,390]) {
    const page=await browser.newPage({viewport:{width,height:860},serviceWorkers:'block'});
    page.setDefaultTimeout(12000);
    const errors=[];
    let target='',field='',images=0;
    const $=s=>page.locator(s);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',async route=>{
      const req=route.request(),url=req.url();
      if(req.method()!=='GET' || !url.startsWith(origin+'/')) {
        errors.push('unexpected');
        return route.abort();
      }
      if(/\/(original|output)$/.test(url)) images++;
      if(!target || url!==origin+'/api/'+target) return route.continue();
      // 连续读到相同的异常字段也不能展示。只改临时回包，不改库。
      const response=await route.fetch({maxRedirects:0});
      const data=await response.json();
      data[field]=field==='brief_version'?'3':'unknown';
      await route.fulfill({response,json:data});
    });
    async function cleared() {
      await $('#stop').waitFor({state:'hidden'});
      assert.equal(await $('figure img[src],#attempt option').count(),0);
      assert.equal(await $('#detail').textContent(),'');
      assert.equal(await $('#version').textContent(),'');
      assert(await $('#retry').isHidden());
      assert(await $('#peer').isHidden());
    }
    async function restore() {
      target='';
      await $('#refresh').click();
      await $('#peer').waitFor();
      assert.equal(await $('figure img:visible').count(),2);
    }
    await page.goto(origin+'/#'+process.env.PREVIEW_TOKEN);
    await $('#peer').waitFor();
    const original=await $('#version').textContent();
    for(field of ['host','projection','brief_version']) {
      target='0';
      images=0;
      await $('#refresh').click();
      await cleared();
      assert.equal(images,0);
    }
    target='1';
    field='host';
    await $('#refresh').click();
    await $('#menuStatus').filter({hasText:'部分任务未能核对'}).waitFor();
    assert.equal(await $('#slot option').nth(1).textContent(),'任务 2');
    assert(await $('#peer').isHidden());
    assert.equal(await $('#version').textContent(),original);
    assert.equal(await $('figure img:visible').count(),2);
    await restore();
    target='1';
    field='brief_version';
    await $('#peer').selectOption('1');
    await cleared();
    await restore();
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'invalid view on current, menu and selected peer, valid refresh');
    await page.close();
  }
} finally {await browser.close();}
