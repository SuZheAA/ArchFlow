import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';
import {checkEdges} from './edges_check.mjs';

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
    if(process.env.STUDIO_PARENT) {
      await start();
      await $('#image').waitFor();
      await page.reload();
      await $('#image').waitFor();
      await $('#seed').fill('0');
      await $('#confirm').check();
      await $('#submit').click();
      await $('#revision').waitFor();
      assert.equal(await $('#parent option').count(),2);
      assert.equal(await $('#parent').inputValue(),'');
      await $('#parent').selectOption(process.env.STUDIO_PARENT);
      assert.equal(await $('#parentId').textContent(),'父版号 '+process.env.STUDIO_PARENT);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await $('#decision').selectOption('reject');
      await $('#reason').fill('不同的种子');
      await $('#comment').fill('重启后的设计分支');
      await $('#approve').check();
      await $('#save').click();
      await $('#reopen').waitFor();
      await $('#source').selectOption('1');
      await page.waitForFunction(()=>document.getElementById('host').textContent.endsWith('平行'));
      assert.equal(await $('#parentId').textContent(),'');
      await $('#confirm').check();
      await $('#submit').click();
      await $('#revision').waitFor();
      assert.equal(await $('#parent option').count(),1);
      assert.deepEqual(errors,[]);
      await page.close();
      console.log('PASS',host,width,'explicit parent after restart, reload and source switch');
      continue;
    }
    for(const i of [0,1]) {
      await start();
      await $('#image').waitFor();
      if(i) await $('#source').selectOption('1');
      const projection=i?'平行':'透视';
      await page.waitForFunction(p=>document.getElementById('host').textContent.endsWith(p),projection);
      assert.equal(await $('#host').textContent(),host+' · '+projection);
      if(!process.env.STUDIO_VERSIONS) await checkEdges(page,origin,projection);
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
      if(process.env.STUDIO_VERSIONS) {
        assert.equal(await $('#parent option').count(),1);
        assert(await $('#save').isDisabled());
        const [preview]=await Promise.all([page.waitForEvent('popup'),$('#open').click()]);
        await preview.locator('#output img').waitFor();
        assert((await preview.locator('#detail').textContent()).includes(host+' · '+projection));
        assert(result.includes((await preview.locator('#detail').textContent()).split(' · ').at(-1)));
        assert(await preview.locator('#original img').isVisible());
        await preview.close();
        await $('#decision').selectOption('keep');
        await $('#reason').fill('仅供测试');
        await $('#approve').check();
        await $('#comment').fill('模拟流程验证');
        assert(!(await $('#approve').isChecked()));
        assert(await $('#save').isDisabled());
        await $('#approve').check();
        await $('#save').click();
        await $('#reopen').waitFor();
        assert(await $('#save').isDisabled());
        const id=(await $('#receipt').textContent()).slice(-64);
        assert.match(id,/^[0-9a-f]{64}$/);
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        const [saved]=await Promise.all([page.waitForEvent('popup'),$('#reopen').click()]);
        await saved.locator('#output img').waitFor();
        assert.equal(await saved.locator('#version').textContent(),id);
        assert(await saved.locator('#retry').isHidden());
        assert(await saved.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        await saved.close();
        await $('#seed').fill(String(81+i));
        assert(await $('#revision').isHidden());
        assert.equal(await $('#receipt').textContent(),'');
        await $('#confirm').check();
        await $('#submit').click();
        await $('#revision').waitFor();
        await $('#parent').selectOption(id);
        assert.equal(await $('#comment').inputValue(),'');
        await $('#decision').selectOption('revise');
        await $('#reason').fill('换种子');
        {
          await $('#comment').fill('这条评语尚未保存');
          await $('#approve').check();
          const route=origin+'/api/studio/edges';
          await page.route(route,r=>r.fulfill({status:409}));
          await $('#edgePanel > summary').click();
          await $('#edges button').click();
          await page.waitForFunction(()=>document.getElementById('edgeStatus').textContent.includes('未能核验'));
          await page.unroute(route);
          assert(await $('#image').isHidden());
          assert(await $('#revision').isHidden());
          assert(await $('#save').isDisabled());
          assert.equal(await $('#reason').inputValue(),'');
          await $('#reload').click();
          await $('#image').waitFor();
          assert.equal(await $('#seed').inputValue(),String(81+i));
          if(i) {
            await $('#seed').fill('93');
            await $('#seed').fill(String(81+i));
          }
          assert(await $('#submit').isDisabled());
          await $('#confirm').check();
          await $('#submit').click();
          await $('#revision').waitFor();
          assert.equal(await $('#parent').inputValue(),i?'':id);
          assert.equal(await $('#decision').inputValue(),i?'':'revise');
          assert.equal(await $('#reason').inputValue(),i?'':'换种子');
          assert.equal(await $('#comment').inputValue(),i?'':'这条评语尚未保存');
          assert(!(await $('#approve').isChecked()));
          assert(await $('#save').isDisabled());
          if(i) {
            await $('#parent').selectOption(id);
            await $('#decision').selectOption('revise');
            await $('#reason').fill('换种子');
          }
          console.log('PASS',host,width,i?'seed change discards draft':'same candidate restores text and parent, new consent required');
        }
        for(const [field,value] of [['comment','退台\u200b修改'],['reason','换\u200d种子'],
                                      ['comment','组合表情 👩\u200d💻'],['comment','\ufeff选项']]){
          await $('#'+field).fill(value);
          assert.equal(await $('#'+field).getAttribute('aria-invalid'),'true');
          assert.match(await $('#validation').textContent(),field==='comment'?/评语/:/理由/);
          await $('#approve').check();
          assert(await $('#save').isDisabled());
          assert.equal(await $('#parent').inputValue(),id);
          assert.equal(await $('#'+field).inputValue(),value);
          await $('#'+field).fill(field==='comment'?'模拟分支测试':'换种子');
          assert.equal(await $('#validation').textContent(),'');
          assert(!(await $('#approve').isChecked()));
        }
        await $('#comment').fill('模拟分支测试 🏠');
        await $('#approve').check();
        await $('#save').click();
        await $('#reopen').waitFor();
        assert.notEqual((await $('#receipt').textContent()).slice(-64),id);
        assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
        console.log('PASS',host,width,projection,'version, reopen and child');
        if(i===0){
          await $('#comment').fill('父版需要重新选择');
          await page.route(origin+'/api/studio/edges',r=>r.fulfill({status:409}),{times:1});
          await $('#edges button').click();
          await page.waitForFunction(()=>document.getElementById('edgeStatus').textContent.includes('未能核验'));
          await page.route(origin+'/api/studio/source?*',r=>r.fulfill({status:409}),{times:1});
          await $('#reload').click();
          await page.waitForFunction(()=>document.getElementById('note').textContent.includes('无法核对'));
          await $('#reload').click();
          await $('#image').waitFor();
          await $('#confirm').check();
          await $('#submit').click();
          await $('#revision').waitFor();
          assert.equal(await $('#comment').inputValue(),'父版需要重新选择');
          assert.equal(await $('#parent').evaluate(s=>s.selectedIndex),-1);
          assert((await $('#parentId').textContent()).includes('原父版未能恢复'));
          await $('#approve').check();
          assert(await $('#save').isDisabled());
          // 尚未重新选择时再次失败，不能把「未选」恢复成「无父版」。
          await page.route(origin+'/api/studio/edges',r=>r.fulfill({status:409}),{times:1});
          await $('#edges button').click();
          await page.waitForFunction(()=>document.getElementById('edgeStatus').textContent.includes('未能核验'));
          await $('#reload').click();
          await $('#image').waitFor();
          await $('#confirm').check();
          await $('#submit').click();
          await $('#revision').waitFor();
          assert.equal(await $('#parent').evaluate(s=>s.selectedIndex),-1);
          assert((await $('#parentId').textContent()).includes('原父版未能恢复'));
          assert(!(await $('#approve').isChecked()));
          await $('#approve').check();
          assert(await $('#save').isDisabled());
          await $('#parent').selectOption({index:0});
          assert(!(await $('#approve').isChecked()));
          assert.equal(await $('#parentId').textContent(),'');
          console.log('PASS',host,width,'lost parent requires explicit choice');
        }
        await page.route(origin+'/api/studio/save',r=>r.fulfill({status:409}),{times:1});
        await $('#approve').check();
        await $('#save').click();
        await page.waitForFunction(()=>document.getElementById('note').textContent.includes('保存结果未确认'));
        assert(await $('#revision').isHidden());
        assert(await $('#image').isHidden());
        assert.equal(await $('#comment').inputValue(),'');
        assert.equal(await $('#receipt').textContent(),'');
        assert.equal(await $('#reopen').getAttribute('href'),null);
        await page.reload();
        continue;
      }
      assert(await $('#revision').isHidden());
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
      assert(await $('#revision').isHidden());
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
