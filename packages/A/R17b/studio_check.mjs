import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const [port,host]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port;
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for(const width of [1280,390]) {
    const page=await browser.newPage({viewport:{width,height:900}});
    const errors=[];
    page.setDefaultTimeout(20000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*', r=>{
      const url=r.request().url();
      if(url.startsWith(origin+'/') || url.startsWith('blob:')) return r.continue();
      errors.push('external');
      return r.abort();
    });
    const $=s=>page.locator(s);
    const start=()=>page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    for(const i of [0,1]) {
      await start();
      await $('#image').waitFor();
      if(i) await $('#source').selectOption('1');
      const projection=i?'平行':'透视';
      await page.waitForFunction(p=>document.getElementById('host').textContent.endsWith(p),projection);
      assert.equal(await $('#host').textContent(),host+' · '+projection);
      assert.match(await $('#sha').textContent(),/^[a-f0-9]{64}$/);
      assert(await $('#submit').isDisabled());
      await $('#confirm').check();
      await $('#seed').fill('4294967296');
      assert(!(await $('#confirm').isChecked()));
      await $('#confirm').check();
      assert(await $('#submit').isDisabled());
      await $('#seed').fill(String(73+i));
      await $('#confirm').check();
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await $('#submit').click();
      await $('#open').waitFor();
      const result=await $('#note').textContent();
      assert(result.includes('已完成'));
      assert(await $('#recovery').isHidden());
      assert.equal(await $('#ids').textContent(),'');
      if(width===390) assert(result.includes('已有任务'));
      assert(await $('#submit').isDisabled());
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await $('#open').click();
      await $('#output img').waitFor();
      assert((await $('#detail').textContent()).includes(host+' · '+projection));
      assert(result.includes((await $('#detail').textContent()).split(' · ').at(-1)));
      assert(await $('#original img').isVisible());
      assert(await $('#retry').isHidden());
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      console.log('PASS',host,width,projection,'seed',73+i,'simulation and selected result');
    }
    await start();
    await $('#image').waitFor();
    if(process.env.STUDIO_RUNNING) {
      const [pid,key,run]=process.env.STUDIO_RUNNING.split(' ');
      await $('#confirm').check();
      await $('#submit').click();
      await $('#recovery summary').click();
      assert.equal(await $('#ids').textContent(),'项目 '+pid+' · 配置 '+key+' · 任务 '+run+' · 尝试 1');
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await $('#seed').fill('123');
      assert(await $('#recovery').isHidden());
      assert.equal(await $('#ids').textContent(),'');
      console.log('PASS',host,width,'running attempt, reset');
    }
    await page.route(origin+'/api/studio/image**',r=>r.fulfill({status:409}));
    await $('#reload').click();
    await page.waitForFunction(()=>document.getElementById('note').textContent.startsWith('无法核对'));
    assert(await $('#image').isHidden());
    assert.equal(await $('#prompt').textContent(),'');
    assert(await $('#confirm').isDisabled());
    assert.deepEqual(errors,[]);
    await page.close();
  }
} finally {await browser.close();}
