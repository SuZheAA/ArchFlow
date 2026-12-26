import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium} = createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci', 'package.json'))('@playwright/test');
const browser = await chromium.launch({channel: process.env.ARCHFLOW_BROWSER || 'msedge', args:['--disable-gpu']});
const origin = 'http://127.0.0.1:'+process.argv[2];
try {
  for (const width of [1280,390]) {
    const page = await browser.newPage({viewport:{width,height:850}});
    const errors = [];
    page.setDefaultTimeout(10000);
    page.on('pageerror', e=>errors.push(e.name));
    await page.route('**/*', route=>{
      const url=route.request().url();
      if (url.startsWith(origin+'/') || url.startsWith('blob:')) return route.continue();
      errors.push('external');
      return route.abort();
    });
    await page.goto(origin+'/#'+process.env.PREVIEW_TOKEN);
    const $=s=>page.locator(s);
    await $('#original img').waitFor();
    if (width===1280) {
      await $('#retry').click();
      await $('#output img').waitFor();
    }
    assert.equal(await $('#attempt').inputValue(),'2');
    await $('#attempt').selectOption('1');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('TIMEOUT'));
    assert.equal(await $('#output img').isVisible(),false);
    assert.equal(await $('#retry').isVisible(),false);
    await $('#attempt').selectOption('2');
    await $('#output img').waitFor();
    assert.match(await $('#detail').textContent(),/SketchUp/);
    await $('#slot').selectOption('1');
    await page.waitForFunction(()=>document.querySelector('#detail').textContent.includes('Rhino'));
    assert.equal(await $('#attempt').inputValue(),'1');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    for(const id of ['original','output']){
      const other=id==='original'?'output':'original';
      await $('#'+id+' button').click();
      assert(await $('#'+id+' div').evaluate(n=>n.scrollWidth>n.clientWidth));
      assert.equal(await $('#'+other+' button').getAttribute('aria-pressed'),'false');
      await $('#'+id+' button').click();
    }
    assert(await $('#snapshot').isHidden());
    // 只替换测试页的可选版本字段，验证旧版回执、切换和异常清屏。
    const route=origin+'/api/1';
    await page.route(route,async r=>{
      const response=await r.fetch();
      await r.fulfill({response,json:{...await response.json(),version:'f'.repeat(64),
        brief_version:3, model:{model_id:'<i>测试</i>',revision:null},
        settings:[{name:'seed',value:0}]}});
    });
    await $('#refresh').click();
    await $('#snapshot').waitFor();
    assert.equal(await $('#version').textContent(),'f'.repeat(64));
    assert.equal(await $('#brief').textContent(),'v3');
    assert.equal(await $('#model').textContent(),'<i>测试</i>');
    assert.equal(await $('#model i').count(),0);
    assert.equal(await $('#settings').textContent(),'种子 0');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#slot').selectOption('0');
    await $('#output img').waitFor();
    assert(await $('#snapshot').isHidden());
    await $('#slot').selectOption('1');
    await $('#snapshot').waitFor();
    await page.unroute(route);
    await page.route(route,r=>r.fulfill({status:409}));
    await $('#refresh').click();
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('未能验证'));
    assert(await $('#snapshot').isHidden());
    for (const id of ['version','brief','model','settings']) assert.equal(await $('#'+id).textContent(),'');
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'attempts, history, selection, independent zoom');
    await page.close();
  }
} finally {await browser.close()}
