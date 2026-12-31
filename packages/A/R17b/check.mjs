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
      await $('#guidance').waitFor();
      assert.match(await $('#guidance').textContent(),/手动重试/);
      await $('#retry').click();
      await $('#output img').waitFor();
    }
    assert.equal(await $('#attempt').inputValue(),'2');
    await $('#attempt').selectOption('1');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('TIMEOUT'));
    assert.equal(await $('#output img').isVisible(),false);
    assert.equal(await $('#retry').isVisible(),false);
    assert.match(await $('#guidance').textContent(),/历史尝试/);
    await $('#slot').selectOption('2');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('SOURCE_MISMATCH'));
    assert.match(await $('#guidance').textContent(),/不可重试.*宿主视图.*修正后的配置/);
    assert(!(await page.locator('body').textContent()).includes('fixture-detail'));
    assert(await $('#retry').isHidden() && await $('#output img').isHidden());
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#slot').selectOption('0');
    await $('#output img').waitFor();
    assert(await $('#guidance').isHidden());
    assert.equal(await $('#guidance').textContent(),'');
    await $('#attempt').selectOption('1');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('TIMEOUT'));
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
    const first=origin+'/api/0';
    const route=origin+'/api/1';
    await page.route(first,async r=>{
      const response=await r.fetch();
      await r.fulfill({response,json:{...await response.json(),version:'a'.repeat(64),settings:[]}});
    });
    await page.route(route,async r=>{
      const response=await r.fetch();
      await r.fulfill({response,json:{...await response.json(),version:'f'.repeat(64),
        decision:'revise',recorded_at:'2026-12-27T01:02:03.012500Z',
        brief_version:3, model:{model_id:'<i>测试</i>',revision:null},
        settings:[{name:'seed',value:0}]}});
    });
    await $('#refresh').click();
    await $('#snapshot').waitFor();
    assert.equal(await $('#version').textContent(),'f'.repeat(64));
    assert.equal(await $('#brief').textContent(),'v3');
    assert.equal(await $('#choice').count(),1);
    assert.equal(await $('#choice').textContent(),'修改');
    assert.equal(await $('#recorded').textContent(),'2026-12-27 01:02:03.012500 UTC');
    assert.equal(await $('#model').textContent(),'<i>测试</i>');
    assert.equal(await $('#model i').count(),0);
    assert.equal(await $('#settings').textContent(),'种子 0');
    await page.waitForFunction(()=>document.querySelector('#slot option').textContent.includes('aaaaaaaa'));
    assert.deepEqual(await $('#slot option').allTextContents(),['任务 1 · aaaaaaaa','任务 2 · ffffffff','任务 3']);
    assert.equal(await $('#slot').inputValue(),'1');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#slot').selectOption('0');
    await $('#output img').waitFor();
    await $('#snapshot').waitFor();
    assert.equal(await $('#settings').textContent(),'无参数');
    assert.equal(await $('#choice').textContent(),'未提供');
    assert.equal(await $('#recorded').textContent(),'未记录');
    await page.unroute(first);
    await page.route(first,async r=>{
      const response=await r.fetch();
      await r.fulfill({response,json:{...await response.json(),version:'a'.repeat(64),decision:'constructor',recorded_at:'not a timestamp'}});
    });
    await $('#refresh').click();
    await page.waitForFunction(()=>document.querySelector('#settings').textContent==='未提供');
    assert.equal(await $('#choice').textContent(),'未提供');
    assert.equal(await $('#recorded').textContent(),'未记录');
    await page.unroute(first);
    await page.route(first,r=>r.fulfill({status:409}));
    await $('#slot').selectOption('1');
    await $('#snapshot').waitFor();
    assert.equal(await $('#slot option').first().textContent(),'任务 1');
    assert.equal(await $('#slot option').nth(1).textContent(),'任务 2 · ffffffff');
    // Delay a previously authorized sibling until after the next refresh fails.
    await page.unroute(first);
    await page.evaluate(()=>{
      const json=Response.prototype.json;
      Response.prototype.json=async function() {
        const data=await json.call(this);
        if (this.url.endsWith('/api/0')) {
          Response.prototype.json=json;
          return new Promise(resolve=>{window.finishOld=()=>resolve({...data,version:'b'.repeat(64)})});
        }
        return data;
      };
    });
    await $('#refresh').click();
    await page.waitForFunction(()=>!!window.finishOld);
    await page.unroute(route);
    await page.route(route,r=>r.fulfill({status:409}));
    await $('#refresh').click();
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('未能验证'));
    assert(await $('#snapshot').isHidden());
    await page.evaluate(()=>window.finishOld());
    assert.deepEqual(await $('#slot option').allTextContents(),['任务 1','任务 2','任务 3']);
    for (const id of ['version','brief','model','settings','choice','recorded']) assert.equal(await $('#'+id).textContent(),'');
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'attempts, permanent failure, history, selection, independent zoom');
    await page.close();
  }
} finally {await browser.close()}
