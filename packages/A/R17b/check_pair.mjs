import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
const origin='http://127.0.0.1:'+process.argv[2];
try {
  for(const width of [1280,390]) {
    const page=await browser.newPage({viewport:{width,height:860}});
    const errors=[];
    page.setDefaultTimeout(12000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',r=>{
      const req=r.request();
      if(req.method()==='GET' && (req.url().startsWith(origin+'/') || req.url().startsWith('blob:')))
        return r.continue();
      errors.push('unexpected');
      return r.abort();
    });
    await page.goto(origin+'/#'+process.env.PREVIEW_TOKEN);
    const $=s=>page.locator(s);
    const digest=id=>$('#'+id+' img').evaluate(async img=>{
      const canvas=document.createElement('canvas');
      canvas.width=img.naturalWidth;
      canvas.height=img.naturalHeight;
      const ctx=canvas.getContext('2d');
      ctx.drawImage(img,0,0);
      const raw=ctx.getImageData(0,0,canvas.width,canvas.height).data;
      return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',raw)));
    });
    const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
    await $('#peer').waitFor();
    const first=await $('#version').textContent();
    const firstImage=await digest('output');
    const original=await digest('original');
    await $('#slot').selectOption('1');
    await $('#peer').waitFor();
    const current=await $('#version').textContent();
    const currentImage=await digest('output');
    assert.notEqual(current,first);
    assert.notDeepEqual(currentImage,firstImage);
    await $('#peer').selectOption('0');
    await $('#pairNote').waitFor();
    assert.equal(await $('#differences .changed').textContent(),'有差异　请求参数及来源');
    assert((await $('#differences').textContent()).includes('相机记录、标准图字节、模板快照、编译提示'));
    assert((await $('#pairNote').textContent()).includes(first));
    assert.equal(await $('#version').textContent(),current);
    assert.deepEqual(await digest('original'),firstImage);
    assert.deepEqual(await digest('output'),currentImage);
    assert.equal(await $('#peer').inputValue(),'0');
    assert(await $('#snapshot').isHidden());
    for (const [selector,version] of [['#pairNote',first],['#currentNote',current]]) {
      await $(selector+' summary').click();
      assert.equal(await $(selector+' code').textContent(),version);
      assert(await fits());
      await $(selector+' summary').click();
    }
    assert(await $('#retry').isHidden());
    assert(await fits());
    if(process.env.ARCHFLOW_CAPTURE)
      await page.screenshot({path:resolve(process.env.ARCHFLOW_CAPTURE,'pair-'+width+'.png'),fullPage:true});
    await $('#original button').click();
    assert.equal(await $('#original button').getAttribute('aria-pressed'),'true');
    assert.equal(await $('#output button').getAttribute('aria-pressed'),'false');
    await $('#peer').selectOption('');
    await $('#peer').waitFor();
    assert(await $('#pairNote').isHidden());
    assert(await $('#differences').isHidden());
    assert.equal(await $('#differences').textContent(),'');
    assert.deepEqual(await digest('original'),original);
    assert.equal(await $('#original button').getAttribute('aria-pressed'),'false');
    assert(await fits());

    // Replace only one response at a time after a real pair has been displayed.
    const input=origin+'/api/0/1/original';
    await page.route(input,async route=>{
      const response=await route.fetch();
      const body=await response.body();
      body[body.length-1]^=1;
      await route.fulfill({response,body});
    });
    await $('#peer').selectOption('0');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('字节不同'));
    assert.equal(await $('img[src]').count(),0);
    await page.unroute(input);
    await $('#refresh').click();
    await $('#peer').waitFor();
    const summary=origin+'/api/compare/0/1/summary';
    await page.route(summary,async route=>{
      const response=await route.fetch();
      const json=await response.json();
      json.versions.reverse();
      await route.fulfill({response,json});
    });
    await $('#peer').selectOption('0');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('未能验证'));
    assert.equal(await $('img[src]').count(),0);
    assert.equal(await $('#differences').textContent(),'');
    await page.unroute(summary);
    await $('#refresh').click();
    await $('#peer').waitFor();
    const task=origin+'/api/1';
    let count=0;
    await page.route(task,r=>++count===1?r.continue():r.fulfill({status:409}));
    await $('#peer').selectOption('0');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('未能验证'));
    assert.equal(await $('img[src]').count(),0);
    assert.equal(await $('#version').textContent(),'');
    assert.equal(await $('#pairNote').textContent(),'');
    assert(await $('#peer').isHidden());
    await page.unroute(task);
    await $('#refresh').click();
    await $('#peer').waitFor();
    await $('#peer').selectOption('0');
    await $('#pairNote').waitFor();
    await $('#refresh').click();
    await $('#peer').waitFor();
    assert.equal(await $('#peer').inputValue(),'');
    assert.equal(await $('#pairNote').textContent(),'');
    assert.deepEqual(await digest('original'),original);
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'selected versions, exact decoded pixels, independent zoom, changed input, final denial, reset');
    await page.close();
  }
} finally {await browser.close()}
