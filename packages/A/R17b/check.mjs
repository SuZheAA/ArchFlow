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
    let posts=0;
    page.on('request',r=>{if(r.method()==='POST') posts++});
    const pause=async path=>page.evaluate(target=>{
      const original=window.fetch;
      window.pending=null;
      window.fetch=async (url,options)=>{
        if(!String(url).endsWith(target)) return original(url,options);
        window.fetch=original;
        const response=await original(url,options);
        const data=await response.json();
        return {ok:response.ok,headers:response.headers,json:()=>new Promise(finish=>{
          window.pending={signal:options.signal,release:()=>finish(data)};
        })};
      };
    },path);
    const late=()=>page.evaluate(async()=>{
      window.pending.release();
      await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
    });
    const stopped=async()=>{
      await page.waitForFunction(()=>!document.querySelector('#refresh').disabled);
      assert(await page.evaluate(()=>window.pending.signal.aborted));
      assert.equal(await page.evaluate(()=>document.activeElement.id),'refresh');
      assert(await $('#stop').isHidden() && await $('#retry').isHidden());
      assert.equal(await $('figure img[src]').count(),0);
      assert.equal(await $('#attempt option').count(),0);
    };
    if (width===1280) {
      await $('#guidance').waitFor();
      assert.match(await $('#guidance').textContent(),/手动重试/);
      // 发出前断线也不能保留可再提交的旧按钮。只在刷新核实状态后才允许手动重试。
      await page.evaluate(()=>{
        const saved=window.fetch;
        window.fetch=(url,options)=>{
          if(options.method!=='POST') return saved(url,options);
          window.fetch=saved;
          return Promise.reject(new TypeError('offline'));
        };
      });
      await $('#retry').click();
      await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('重试可能已提交'));
      assert.equal(posts,0);
      assert(await $('#retry').isHidden() && await $('#stop').isHidden());
      assert.equal(await $('#attempt option').count(),0);
      await $('#refresh').click();
      await $('#retry').waitFor();
      assert.equal(await $('#attempt').inputValue(),'1');
      // 让服务端实际完成模拟重试，再扣住响应正文。停止等待不能撤销它或自动重发。
      await pause('/retry');
      await $('#retry').click();
      await page.waitForFunction(()=>!!window.pending);
      assert(await $('#refresh').isDisabled() && await $('#stop').isVisible());
      await $('#stop').focus();
      await page.keyboard.press('Enter');
      await stopped();
      assert.match(await $('#status').textContent(),/重试可能已提交.*刷新/);
      await $('#refresh').click();
      await $('#output img').waitFor();
      assert.equal(await $('#attempt option').count(),2);
      assert.equal(await $('#attempt').inputValue(),'2');
      await $('#attempt').selectOption('1');
      await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('TIMEOUT'));
      await late();
      assert.equal(await $('#attempt').inputValue(),'1');
      assert(await $('#output img').isHidden() && await $('#retry').isHidden());
      await $('#refresh').click();
      await $('#output img').waitFor();
      assert.equal(posts,1);
    }
    for(const role of ['original','output']) {
      await page.route(origin+'/api/0/2/'+role,async route=>{
        const response=await route.fetch({url:origin+'/api/1/1/'+role});
        assert(response.ok());
        await route.fulfill({response});
      },{times:1});
      await $('#refresh').click();
      await page.waitForFunction(()=>document.querySelector('#stop').hidden);
      assert.equal(await $('img[src]').count(),0,'wrong attempt displayed');
      assert.match(await $('#status').textContent(),/图片摘要/);
      assert(await $('#retry').isHidden());
      await $('#refresh').click();
      await $('#output img').waitFor();
      assert.equal(await $('#attempt').inputValue(),'2');
      assert.equal(posts,width===1280?1:0);
    }
    console.log('PASS',width,'attempt 2 original and output substitution blocked, no duplicate POST');
    const previous=origin+'/api/0?number=1';
    // 两次读取都错回最新记录也不能让历史选择跳到成功结果。取图前拒绝矛盾的账本。
    let requestedImages=0;
    const countImages=r=>{if(/\/(original|output)$/.test(r.url())) requestedImages++};
    page.on('request',countImages);
    for(const problem of ['selection','number','status','late','retryable','type']) {
      const wrong=async route=>{
        const response=await route.fetch({url:origin+'/api/0',maxRedirects:0});
        const data=await response.json();
        assert.equal(data.selected,2);
        if(problem==='number') data.attempts[1].number=1;
        if(problem==='status') data.attempts[1].status='failed';
        if(problem==='late') data.attempts[0].late=-1;
        if(problem==='retryable') data.retryable=true;
        if(problem==='type') data.selected='2';
        await route.fulfill({response,json:data});
      };
      const history=problem==='selection';
      const path=history?previous:origin+'/api/0';
      await page.route(path,wrong);
      requestedImages=0;
      if(history) await $('#attempt').selectOption('1');
      else await $('#refresh').click();
      await page.waitForFunction(()=>document.querySelector('#stop').hidden);
      assert.equal(requestedImages,0,problem);
      assert.equal(await $('img[src],#attempt option').count(),0);
      assert.match(await $('#status').textContent(),/未能验证/);
      assert(await $('#retry').isHidden());
      await page.unroute(path,wrong);
      await $('#refresh').click();
      await $('#output img').waitFor();
      assert.equal(await $('#attempt').inputValue(),'2');
    }
    page.off('request',countImages);
    assert.equal(posts,width===1280?1:0);
    console.log('PASS',width,'wrong selection and five inconsistent attempt fields refused before images');
    // 同一历史尝试有迟到回执时，旧数据和原图一起作废。手动刷新仍回到最新尝试。
    let historyReads=0;
    const update=async route=>{
      if(++historyReads===1) return route.continue();
      const res=await route.fetch();
      const row=await res.json();
      row.attempts[0].late++;
      await route.fulfill({response:res,json:row});
    };
    await page.route(previous,update);
    await $('#attempt').selectOption('1');
    await page.waitForFunction(()=>document.querySelector('#stop').hidden);
    assert.equal(historyReads,2);
    assert.equal(await $('img[src],#attempt option').count(),0);
    assert.match(await $('#status').textContent(),/未能验证/);
    await page.unroute(previous,update);
    await $('#refresh').click();
    await $('#output img').waitFor();
    assert.equal(await $('#attempt').inputValue(),'2');
    assert.equal(posts,width===1280?1:0);
    console.log('PASS',width,'historical attempt revalidated, changed late count refused');
    await page.clock.install();
    await pause('/api/0');
    await $('#refresh').click();
    await page.waitForFunction(()=>!!window.pending);
    await page.clock.fastForward(31000);
    await stopped();
    assert.match(await $('#status').textContent(),/超时/);
    await $('#slot').selectOption('1');
    await $('#output img').waitFor();
    await late();
    assert.match(await $('#detail').textContent(),/Rhino/);
    await $('#slot').selectOption('0');
    await $('#output img').waitFor();
    console.log('PASS',width,'timeout recovery, late reply ignored, verified retry POST count',posts);
    assert.equal(await $('#attempt').inputValue(),'2');
    await $('#attempt').selectOption('1');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('TIMEOUT'));
    assert.equal(await $('#output img').isVisible(),false);
    assert.equal(await $('#retry').isVisible(),false);
    assert.match(await $('#guidance').textContent(),/历史尝试/);
    await $('#slot').selectOption('2');
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('SOURCE_MISMATCH'));
    assert.match(await $('#guidance').textContent(),/不可重试.*宿主视图.*修正后的配置/);
    // 相机改变也可能被配置复核归为版本冲突。只替换失败码，保留原有任务状态。
    const blocked=origin+'/api/2';
    const beforeRefresh=posts;
    await page.route(blocked,async r=>{
      const response=await r.fetch({maxRedirects:0});
      const data=await response.json();
      data.attempts[0].error='VERSION_STALE';
      await r.fulfill({response,json:data});
    });
    await $('#refresh').click();
    await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('VERSION_STALE'));
    assert.match(await $('#guidance').textContent(),/不可重试.*视图.*相机.*模板.*模型能力版本.*相同配置会返回原任务/);
    assert.equal(posts,beforeRefresh);
    await page.unroute(blocked);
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
    assert.equal(posts,width===1280?1:0);
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'attempts, permanent failure, history, selection, independent zoom');
    await page.close();
  }
} finally {await browser.close()}
