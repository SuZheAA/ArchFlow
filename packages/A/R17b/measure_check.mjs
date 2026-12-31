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
    const info=page.waitForResponse(origin+'/api/points/info');
    await page.goto(origin+'/measure#'+process.env.PREVIEW_TOKEN);
    const original=await (await info).json();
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
    await page.route('**/api/points/info',r=>r.fulfill({status:409}),{times:1});
    await page.check('#confirm');
    await page.click('#save');
    await page.waitForFunction(()=>document.querySelector('#image').width===1);
    assert.ok(await page.isDisabled('#save'));
    // 复用本次合成登记，每次只改一个条件。异常登记应在读取原图之前停止。
    let imageReads=0;
    page.on('request',req=>{if(/\/api\/points\/[01]$/.test(req.url())) imageReads++});
    for(const change of [
      row=>{delete row.expires}, row=>{row.expires='bad'}, row=>{row.expires=1},
      row=>{row.format='unknown'}, row=>{row.views[0].host='unknown'},
      row=>{row.views[1].host=host==='Rhino'?'sketchup':'rhino'},
      row=>{row.views[1].projection='perspective'}, row=>{row.views.push(row.views[1])},
      row=>{row.views[1].labels.pop()}, row=>{row.views[0].labels[1]=row.views[0].labels[0]},
      row=>{row.views[0].width=0}, row=>{row.views[1].binding=row.views[0].binding}
    ]) {
      const json=structuredClone(original);
      change(json);
      await page.route(origin+'/api/points/info',r=>r.fulfill({json}),{times:1});
      // 页面会移除片段，直接再开同一网址可能只发生页内跳转。
      await page.goto('about:blank');
      const changed=page.waitForResponse(origin+'/api/points/info');
      await page.goto(origin+'/measure#'+process.env.PREVIEW_TOKEN);
      assert.deepEqual(await (await changed).json(),json);
      await page.locator('#status').filter({hasText:'核验失败'}).waitFor();
      assert.ok(await page.isDisabled('#save'));
      assert.ok(await page.locator('fieldset').evaluate(el=>el.disabled));
      assert.equal(await page.textContent('#host'),'');
      assert.equal(imageReads,0);
    }
    // 只改变新建测试页的时钟。先核对有效画面，再模拟回拨、切回和离开。
    assert.ok(Number.isFinite(original.expires));
    await page.addInitScript(epoch=>{
      const base=epoch*1000-60000;
      const now={wall:base,tick:0};
      Date.now=()=>now.wall;
      Object.defineProperty(performance,'now',{value:()=>now.tick});
      window.advance=(wall,tick)=>{now.wall+=wall;now.tick+=tick};
    },original.expires);
    for(const event of ['fit','visibilitychange','pageshow','pagehide']) {
      await page.goto('about:blank');
      await page.goto(origin+'/measure#'+process.env.PREVIEW_TOKEN);
      await page.waitForSelector('fieldset:enabled');
      await page.click('#unknown');
      const state=await page.evaluate(event=>{
        const $=id=>document.getElementById(id);
        window.advance(59000,59000);
        $('fit').click();
        const ready=$('image').width>1 && $('progress').textContent.includes('1/4');
        if(event==='visibilitychange') window.advance(1000,0);
        else if(event!=='pagehide') window.advance(-30000,1000);
        if(event==='fit') $('fit').click();
        else (event==='visibilitychange'?document:window).dispatchEvent(new Event(event));
        return [ready,$('image').width,document.querySelector('fieldset').disabled,
                $('save').disabled,$('point').options.length,$('progress').textContent,
                $('host').textContent,$('xy').textContent,$('confirm').checked];
      },event);
      assert.deepEqual(state,[true,1,true,true,0,'','','',false],event);
    }
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally { await browser.close(); }
