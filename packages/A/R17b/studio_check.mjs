import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';
import {checkEdges} from './edges_check.mjs';

async function checkSourceReads(page) {
  // 单独的测试页。让已读取的正文、解码或摘要在停止后才完成。
  await page.addInitScript(()=>{
    window.delayNext='menu';
    window.controllerSeen=null;
    let release;
    window.finishRead=()=>release();
    function hold(value) {
      window.blocked=true;
      return new Promise(resolve=>{release=()=>{window.blocked=false;resolve(value);};});
    }
    const real=window.fetch.bind(window);
    window.fetch=async(url,opts)=>{
      const phase=String(url).split('?')[0].split('/').pop();
      if(!['sources','source','image'].includes(phase)) throw Error('unexpected request');
      window.controllerSeen=opts.signal;
      const response=await real(url,opts);
      const method=phase==='image'?'blob':'json';
      if((phase==='sources'?'menu':phase)===window.delayNext) {
        window.delayNext='';
        const read=response[method].bind(response);
        response[method]=async()=>hold(await read());
      }
      return response;
    };
    const decode=HTMLImageElement.prototype.decode;
    HTMLImageElement.prototype.decode=async function() {
      await decode.call(this);
      if(window.delayNext==='decode') {window.delayNext='';await hold();}
    };
    const digest=crypto.subtle.digest.bind(crypto.subtle);
    crypto.subtle.digest=async(...args)=>{
      const hash=await digest(...args);
      if(window.delayNext==='digest') {window.delayNext='';return hold(hash);}
      return hash;
    };
    const timer=window.setTimeout.bind(window);
    window.setTimeout=(fn,ms,...args)=>{
      if(ms===30000) window.triggerDeadline=()=>fn(...args);
      return timer(fn,ms,...args);
    };
  });
  const $=s=>page.locator(s);
  const blocked=()=>page.waitForFunction(()=>window.blocked);
  const ready=()=>page.waitForFunction(()=>!document.querySelector('#image').hidden &&
                                          !document.querySelector('#reload').disabled);
  const hide=()=>page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
  const restore=()=>page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
  const release=()=>page.evaluate(async()=>{
    window.finishRead();
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())));
  });
  async function cleared() {
    await page.waitForFunction(()=>!document.querySelector('#reload').disabled);
    assert(await page.evaluate(()=>window.controllerSeen?.aborted===true));
    assert(await $('#stopSource').isHidden());
    assert(await $('#image').isHidden());
    assert.equal(await $('#image').getAttribute('src'),null);
    for(const id of ['host','sha','prompt','meta']) assert.equal(await $('#'+id).textContent(),'');
    for(const id of ['confirm','seed','submit']) assert(await $('#'+id).isDisabled());
  }
  await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
  await blocked();
  await hide();
  assert(await page.evaluate(()=>window.controllerSeen?.aborted===true),'pagehide must cancel source menu');
  await cleared();
  await restore();
  await ready();
  const count=await $('#source option').count();
  assert.equal(count,2);
  await release();
  assert.equal(await $('#source option').count(),count);
  for(const phase of ['source','image','digest','decode']) {
    await page.evaluate(p=>{window.delayNext=p;},phase);
    await $('#reload').click();
    await blocked();
    assert(await $('#reload').isDisabled());
    assert(await $('#stopSource').isVisible());
    if(phase==='source') await page.evaluate(()=>window.triggerDeadline());
    if(phase==='image') await hide();
    if(phase==='digest' || phase==='decode') {
      await $('#stopSource').focus();
      await page.keyboard.press('Enter');
    }
    await cleared();
    if(phase==='source') assert.match(await $('#note').textContent(),/超时/);
    if(phase==='image') await restore();
    else {
      if(phase==='decode') assert.equal(await page.evaluate(()=>document.activeElement.id),'reload');
      await $('#reload').click();
    }
    await ready();
    await $('#source').selectOption('1');
    await ready();
    const state=()=>page.evaluate(()=>['host','sha','prompt','note'].map(k=>document.getElementById(k).textContent)
      .concat(document.getElementById('image').src,document.getElementById('source').value));
    const newer=await state();
    assert.match(newer[0],/平行$/);
    await release();
    assert.deepEqual(await state(),newer);
    await $('#source').selectOption('0');
    await ready();
  }
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
}

// 只替换运行中答复的项目号，保留真实的任务号、尝试、配置和预览状态。
async function checkRunningProject(page,pid) {
  const $=id=>page.locator('#'+id);
  await page.evaluate(expected=>{
    const request=window.fetch.bind(window);
    let project;
    window.fetch=async (path,options)=>{
      const response=await request(path,options);
      if(path.startsWith('/api/studio/source?')) {
        project=(await response.clone().json()).lookup_project;
        if(project!==undefined && project!==expected) throw Error('fixture project');
      }
      if(path!=='/api/studio/submit') return response;
      const row=await response.json();
      if(row.status!=='running' || row.project!==expected) throw Error('fixture run');
      const other=expected==='prj_'+'a'.repeat(24)?'prj_'+'b'.repeat(24):'prj_'+'a'.repeat(24);
      window.changedProject=project===undefined?'prj_x':other;
      return Response.json({...row,project:window.changedProject},{headers:response.headers});
    };
  },pid);
  await $('confirm').check();
  await $('submit').click();
  await page.waitForFunction(()=>!document.getElementById('reload').disabled);
  assert(await page.evaluate(()=>!!window.changedProject));
  assert(await $('recovery').isHidden());
  assert.equal(await $('ids').textContent(),'');
  assert.equal(await $('open').getAttribute('href'),null);
  assert(await $('image').isHidden());
  assert.match(await $('note').textContent(),/提交结果未确认/);
  await page.reload();
  await $('image').waitFor();
}

async function checkLostSave(page,width,host,origin,project) {
  const $=id=>page.locator('#'+id);
  const saved=origin+'/api/studio/save', read=saved+'-receipt';
  await $('seed').fill(String(width));
  await $('confirm').check();
  await $('submit').click();
  await $('revision').waitFor();
  await $('decision').selectOption('revise');
  await $('reason').fill('调节进深');
  await $('comment').fill('等待取舍回执');
  await $('approve').check();
  // 真实请求已落库，模拟浏览器暂时拿不到响应正文。忽略 abort 以覆盖迟到回执。
  await page.evaluate(({saved,read})=>{
    const fetchReal=window.fetch.bind(window);
    window.calls=[];
    window.fetch=async (url,opts)=>{
      const full=new URL(url,location.href).href;
      if(full!==saved && full!==read) return fetchReal(url,opts);
      const data=JSON.parse(opts.body);
      window.calls.push([full,Object.keys(data),data.operation]);
      const response=await fetchReal(url,opts);
      if(full===read) return response;
      const row=await response.json();
      window.savedVersion=row.version;
      return {ok:true,json:()=>new Promise(resolve=>{
        window.releaseSave=()=>resolve(row);
      })};
    };
  },{saved,read});
  await $('save').click();
  await page.waitForFunction(()=>!!window.releaseSave);
  const expected=await page.evaluate(()=>window.savedVersion);
  assert.match(expected,/^[a-f0-9]{64}$/);
  if(width===1280) {
    await $('stopSave').click({timeout:2000});
  } else {
    await page.clock.fastForward(31000);
  }
  await $('lookupSave').waitFor({timeout:3000});
  assert(await $('lookupSave').evaluate(b=>b===document.activeElement));
  assert(await $('image').isHidden());
  assert(await $('revision').isHidden());
  assert.equal(await $('comment').inputValue(),'');
  assert.equal(await $('reopen').getAttribute('href'),null);
  assert.equal(await page.evaluate(()=>window.calls.length),1);
  await page.route(read,r=>r.fulfill({status:409}),{times:1});
  await $('lookupSave').click();
  await page.waitForFunction(()=>document.querySelector('#note').textContent.includes('无法确认'));
  assert(await $('foundSave').isHidden());
  if(width===1280) {
    await page.route(read,async r=>{
      const response=await r.fetch();
      const record=await response.json();
      record.operation='wrong';
      await r.fulfill({response,json:record});
    },{times:1});
    await $('lookupSave').click();
    await $('lookupSave').waitFor();
    assert(await $('foundSave').isHidden());
  } else {
    await page.route(read,async r=>{
      await page.evaluate(()=>{window.queryStarted=true;});
      await page.waitForFunction(()=>window.finishLookup);
      await r.abort().catch(()=>{});
    },{times:1});
    await $('lookupSave').click();
    await page.waitForFunction(()=>window.queryStarted);
    await $('stopLookup').click();
    await page.evaluate(()=>{window.finishLookup=true;});
    await $('lookupSave').waitFor();
    assert(await $('foundSave').isHidden());
  }
  await $('lookupSave').click();
  await $('foundSave').waitFor();
  const recovered=await $('note').textContent();
  assert(recovered.endsWith(expected));
  assert.equal(recovered.includes('仅核对格式，请核实归属'),project===undefined);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  const [view]=await Promise.all([page.waitForEvent('popup'),$('foundSave').click()]);
  await view.locator('#output img').waitFor();
  assert.equal(await view.locator('#version').textContent(),expected);
  assert(await view.locator('#retry').isHidden());
  await view.close();
  const calls=await page.evaluate(()=>window.calls);
  assert.deepEqual(calls.map(c=>c[0]),[saved,read,read,read,read]);
  assert.deepEqual(calls.slice(1).map(c=>c[1]),[['operation'],['operation'],['operation'],['operation']]);
  assert.match(calls[0][2],/^[0-9a-f]{32}$/);
  assert(calls.every(c=>c[2]===calls[0][2]));
  await $('reload').click();
  await $('image').waitFor();
  await page.evaluate(async ()=>{
    window.releaseSave();
    await new Promise(r=>setTimeout(r,20));
  });
  assert.equal(await $('foundSave').getAttribute('href'),null);
  assert(await $('lookupSave').isHidden());
  assert(await $('revision').isHidden());
  assert(!(await $('note').textContent()).includes(expected));
  assert.equal(await page.evaluate(()=>window.calls.length),5);
  console.log('PASS',host,width,'one save, interrupted response, failed lookup, read-only recovery, late body ignored');
}

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const [port,host]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port;
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for(const width of [1280,390]) {
    if(!process.env.STUDIO_VERSIONS) {
      const fresh=await browser.newPage({viewport:{width,height:900}});
      const faults=[];
      fresh.setDefaultTimeout(8000);
      fresh.on('pageerror',e=>faults.push(e.name));
      await fresh.route('**/*',r=>{
        if(r.request().url().startsWith(origin+'/') && r.request().method()==='GET') return r.continue();
        faults.push('unexpected request');
        return r.abort();
      });
      await checkSourceReads(fresh);
      assert.deepEqual(faults,[]);
      await fresh.close();
      console.log('PASS',host,width,'source cancel, deadline, pagehide, late body, digest and decode');
    }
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
    const start=async()=>{
      const [source]=await Promise.all([
        page.waitForResponse(r=>r.url().startsWith(origin+'/api/studio/source?') && r.ok()),
        page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN)
      ]);
      return (await source.json()).lookup_project;
    };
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
      const project=await start();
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
        const receipt=await $('#receipt').textContent();
        assert.equal(receipt.includes('仅核对格式，请核实归属'),project===undefined);
        const id=receipt.slice(-64);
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
    const project=await start();
    await $('#image').waitFor();
    if(process.env.STUDIO_RUNNING) {
      const [pid,key,run]=process.env.STUDIO_RUNNING.split(' ');
      await $('#confirm').check();
      await $('#submit').click();
      await $('#recovery summary').click();
      assert(await $('#revision').isHidden());
      const suffix=project===undefined?'（仅核对格式，请核实归属）':'';
      if(project!==undefined) assert.equal(project,pid);
      assert.equal(await $('#ids').textContent(),'项目 '+pid+suffix+' · 配置 '+key+' · 任务 '+run+' · 尝试 1');
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await $('#seed').fill('123');
      assert(await $('#recovery').isHidden());
      assert.equal(await $('#ids').textContent(),'');
      console.log('PASS',host,width,'running attempt, reset');
      await $('#reload').click();
      await $('#image').waitFor();
      await checkRunningProject(page,pid);
      console.log('PASS',host,width,'running project mismatch hidden');
    }
    if(process.env.STUDIO_VERSIONS) {
      if(width===390) await page.clock.install();
      await checkLostSave(page,width,host,origin,project);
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
