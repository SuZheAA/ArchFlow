import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for (const width of [320,1280]) {
    const page=await browser.newPage({viewport:{width,height:900}});
    const errors=[];
    page.setDefaultTimeout(12000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',r=>{
      if (r.request().url().startsWith(origin+'/') && r.request().method()==='GET') return r.continue();
      errors.push('external or write');
      return r.abort();
    });
    const $=s=>page.locator(s);
    await page.goto(origin+'/paired#'+process.env.PREVIEW_TOKEN);
    const ready=()=>page.waitForFunction(()=>!document.querySelector('#panel').hidden && !document.querySelector('#select').disabled);
    const failed=()=>page.waitForFunction(()=>document.querySelector('#status').dataset.failed==='yes');
    const pixels=()=>page.evaluate(()=>['source','result'].map(id=>{
      const data=document.getElementById(id).getContext('2d').getImageData(0,0,512,512).data;
      let sum=0;
      for(const v of data) sum+=v;
      return sum;
    }));
    await ready();
    assert((await $('#recipe').textContent()).includes('无控制'));
    assert((await $('#recipe').textContent()).includes('20 / 12'));
    const initial=await $('#version').textContent();
    const keys=new Set([initial]);
    assert(await $('#opacity').isDisabled());
    for(let i=1;i<6;i++) {
      await $('#slot').selectOption(String(i));
      await ready();
      keys.add(await $('#version').textContent());
      assert.equal(await $('#opacity').inputValue(),'0');
      assert.equal(await $('#opacity').isDisabled(),i<2);
      assert.equal(await $('#pinPanel').isHidden(),i<4);
      if(i<2) continue;
      const base=await pixels();
      if(i>=4) {
        await $('#near').click();
        assert((await $('#coords').textContent()).includes('列'));
        assert.notDeepEqual(await pixels(),base);
        await $('#far').click();
        assert.equal(await $('#near').getAttribute('aria-pressed'),'false');
        assert.equal(await $('#far').getAttribute('aria-pressed'),'true');
        await $('#far').click();
        assert.deepEqual(await pixels(),base);
      }
      await $('#opacity').focus();
      await page.keyboard.press('End');
      const changed=await pixels();
      for(const j of [0,1])assert.notEqual(changed[j],base[j]);
      await page.keyboard.press('Home');
      assert.deepEqual(await pixels(),base);
    }
    assert.equal(keys.size,6);
    const versions=[...keys];
    const compare=async value=>{
      await $('#reference').selectOption(value);
      await ready();
    };
    const original=await pixels();
    assert.equal(await $('#reference option').count(),6);
    assert.equal(await $('#reference option[value="5"]').count(),0);
    await $('#reference').focus();
    await page.keyboard.press('End');
    await ready();
    assert.equal(await page.evaluate(()=>document.activeElement.id),'reference');
    assert.equal(await $('#leftVersion').textContent(),versions[4]);
    assert.equal(await $('#leftDigest').textContent(),await $('#digest').textContent());
    assert((await $('#difference').textContent()).startsWith('0 / '));
    assert.deepEqual(await pixels(),[original[1],original[1]]);
    await compare('2');
    assert((await $('#leftRecipe').textContent()).includes('controlnet-canny-sdxl-1.0@'));
    assert((await $('#recipe').textContent()).includes('controlnet-depth-sdxl-1.0@'));
    assert.equal(await $('#leftRecipe dd').count(),7);
    const summary=await $('#difference').textContent();
    assert(summary.startsWith('262143 / '));
    assert.equal(await $('#leftVersion').textContent(),versions[2]);
    assert.equal(await $('#version').textContent(),versions[5]);
    assert.equal((await pixels())[1],original[1]);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#near').click();
    assert.equal(await $('#difference').textContent(),summary);
    await $('#near').click();
    for(const kind of ['version','sha256','seed','source','result','expiry','denied','prompt_version','branch','strength','revision','weight']) {
      await page.route('**/api/paired/frame?version='+versions[2],async r=>{
        if(kind==='denied') return r.fulfill({status:409,body:''});
        const res=await r.fetch();
        const data=await res.json();
        if(kind==='expiry') data.valid_seconds=1;
        else if(kind==='seed') data.seed++;
        else if(kind==='prompt_version') data.recipe.prompt_version='1'.repeat(64);
        else if(kind==='branch') data.recipe.control.model=data.recipe.control.model.replace('canny','depth');
        else if(kind==='strength') data.recipe.strength=0.5;
        else if(kind==='weight') data.recipe.control.scale=0.5;
        else if(kind==='revision') data.recipe.base+='x';
        else data[kind]='AA==';
        return r.fulfill({response:res,json:data});
      },{times:1});
      await $('#retry').click();
      await failed();
      assert.deepEqual(await pixels(),[0,0]);
      for(const id of ['version','leftVersion','leftDigest','difference','leftNumbers','recipe','leftRecipe']) {
        assert.equal(await $('#'+id).textContent(),'');
      }
      await $('#retry').click();
      await ready();
      assert.equal(await $('#difference').textContent(),summary);
    }
    await $('#key').fill(initial);
    await $('#find').click();
    await ready();
    assert.equal(await $('#reference').inputValue(),'input');
    assert(await $('#leftInfo').isHidden());
    await compare('4');
    assert.equal(await $('#leftVersion').textContent(),versions[4]);
    assert(await $('#opacity').isDisabled());
    assert(await $('#pinPanel').isHidden());
    await $('#slot').focus();
    await page.keyboard.press('End');
    await ready();
    assert.equal(await page.evaluate(()=>document.activeElement.id),'slot');
    assert.equal(await $('#reference').inputValue(),'input');
    assert.deepEqual(await pixels(),original);
    await page.route('**/api/paired/frame?*',async r=>{
      const response=await r.fetch();
      const data=await response.json();
      data.pins[0].gray=-1;
      return r.fulfill({response,json:data});
    },{times:1});
    await $('#retry').click();
    await failed();
    assert(await $('#pinPanel').isHidden());
    assert.deepEqual(await pixels(),[0,0]);
    await $('#retry').click();
    await ready();
    await $('#toggle').click();
    assert.equal(await $('#toggle').getAttribute('aria-pressed'),'true');
    await page.locator('.crop').first().evaluate(e=>e.scrollTo(111,123));
    await page.waitForFunction(()=>document.querySelectorAll('.crop')[1].scrollLeft===111);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#key').fill(initial.slice(0,10));
    await $('#find').click();
    await failed();
    assert.deepEqual(await pixels(),[0,0]);
    await $('#retry').click();
    await failed();
    assert.deepEqual(await pixels(),[0,0]);
    await $('#key').fill(initial);
    await $('#find').click();
    await ready();
    assert.equal(await $('#version').textContent(),initial);
    for(const kind of ['wrong','broken','expired','error']) {
      await page.route('**/api/paired/frame?*',async r=>{
        if(kind==='error')return r.fulfill({status:409,body:''});
        const res=await r.fetch();
        const data=await res.json();
        if(kind==='wrong')data.version='0'.repeat(64);
        if(kind==='broken')data.result='AA==';
        if(kind==='expired')data.valid_seconds=1;
        return r.fulfill({response:res,json:data});
      },{times:1});
      await $('#retry').click();
      await failed();
      assert(await $('#panel').isHidden());
      assert.deepEqual(await pixels(),[0,0]);
      assert.equal(await $('#version').textContent(),'');
      await $('#retry').click();
      await ready();
    }
    // 模拟两次读取交叠。先完成过期的第一次，第二次仍在等回包。
    let releaseOld,releaseCurrent;
    const old=new Promise(resolve=>{releaseOld=resolve});
    const current=new Promise(resolve=>{releaseCurrent=resolve});
    const route='**/api/paired/frame?*';
    await page.route(route,async r=>{
      await (r.request().url().endsWith(versions[0])?old:current);
      return r.continue();
    },{times:2});
    let started=page.waitForRequest(route);
    await page.evaluate(()=>{window.firstRead=show()});
    await started;
    started=page.waitForRequest(route);
    await page.evaluate(()=>{
      document.getElementById('slot').value='1';
      document.getElementById('slot').dispatchEvent(new Event('change'));
    });
    await started;
    releaseOld();
    await page.evaluate(()=>window.firstRead);
    const locked=await page.evaluate(()=>['slot','reference','retry','key','find'].every(
      id=>document.getElementById(id).matches(':disabled')));
    const blank=await pixels();
    releaseCurrent();
    await ready();
    assert(locked);
    assert.deepEqual(blank,[0,0]);
    assert.equal(await $('#version').textContent(),versions[1]);
    await $('#key').fill(initial);
    await page.keyboard.press('Enter');
    await ready();
    assert.equal(await page.evaluate(()=>document.activeElement.id),'key');
    await $('#find').click();
    await ready();
    assert.equal(await page.evaluate(()=>document.activeElement.id),'find');
    await page.route(route,r=>r.fulfill({status:409,body:''}),{times:1});
    await $('#slot').focus();
    await page.keyboard.press('ArrowDown');
    await failed();
    assert.equal(await page.evaluate(()=>document.activeElement.id),'slot');
    await $('#retry').focus();
    await page.keyboard.press('Enter');
    await ready();
    assert.equal(await page.evaluate(()=>document.activeElement.id),'retry');
    assert.equal(await $('#version').textContent(),versions[1]);
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'overlapping reads, keyboard retry, six versions, paired outputs, recipe checks, left failures, depth pins, overlays, zoom, failed reads, expiry, retry, no writes');
    await page.close();
  }
} catch(e) {
  console.error(e.name,e.stack.split('\n').filter(t=>t.includes('paired_check.mjs:')).map(t=>t.match(/paired_check.mjs:\d+/)?.[0]));
  process.exitCode=1;
} finally {await browser.close()}
