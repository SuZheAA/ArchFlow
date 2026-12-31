import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
const origin='http://127.0.0.1:'+process.argv[2];
try {
  const widths=process.argv[3] ? [Number(process.argv[3])] : [1280,390];
  for(const width of widths) {
    assert([1280,390].includes(width));
    const page=await browser.newPage({viewport:{width,height:860},serviceWorkers:'block'});
    const errors=[];
    let count=0;
    const $=s=>page.locator(s);
    page.setDefaultTimeout(12000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',r=>{
      const req=r.request(), url=req.url();
      if(req.method()==='GET' && (url.startsWith(origin+'/') || url.startsWith('blob:'))) {
        if(url.startsWith(origin+'/api/')) count++;
        return r.continue();
      }
      errors.push('unexpected');
      return r.abort();
    });
    await page.clock.install();
    // 保留服务的实际状态和图片，仅压短指定一侧的有效期，或扣住解码后的状态正文。
    await page.addInitScript(()=>{
      const raw=window.fetch.bind(window);
      const decode=HTMLImageElement.prototype.decode;
      HTMLImageElement.prototype.decode=async function() {
        await decode.call(this);
        if(['decode','peer'].includes(window.fault) && !window.release)
          await new Promise(resolve=>{window.release=resolve});
      };
      window.fetch=async(path,opts)=>{
        const res=await raw(path,opts);
        if(!res.ok || path!=='/api/'+window.target) return res;
        const headers=new Headers(res.headers);
        headers.set('X-Preview-Expires-Ms',String(Date.now()+15000));
        headers.set('X-Preview-Remaining-Ms','15000');
        if(window.fault==='missing') headers.delete('X-Preview-Expires-Ms');
        if(window.fault==='bad') headers.set('X-Preview-Remaining-Ms','-1');
        const response=new Response(await res.text(),{headers});
        if((window.fault==='hold' && ++window.reads===2) ||
           ['body','focus','visible'].includes(window.fault)) {
          const original=response.json.bind(response);
          response.json=async()=>{
            const data=await original();
            await new Promise(resolve=>{window.release=resolve;});
            return data;
          };
        }
        return response;
      };
    });
    async function setup(target,fault='') {
      await page.evaluate(([target,fault])=>{
        Object.assign(window,{target,fault,reads:0,release:null});
      },[target,fault]);
    }
    async function cleared() {
      assert.equal(await $('figure img[src],#attempt option,#differences *').count(),0);
      for(const name of ['version','brief','choice','recorded','model','settings','detail','pairNote','currentNote'])
        assert.equal(await $('#'+name).textContent(),'');
      assert(await $('#retry').isHidden());
      assert(await $('#peer').isHidden());
      assert(await $('#stop').isHidden());
      assert(await $('#refresh').isEnabled());
      for(const text of await $('#slot option').allTextContents()) assert.match(text,/^任务 \d+$/);
    }
    const refresh=async()=>{
      await setup(null);
      await $('#refresh').click();
      await $('#peer').waitFor();
    };
    const idle=()=>page.waitForFunction(()=>document.getElementById('stop').hidden);
    await page.goto(origin+'/#'+process.env.PREVIEW_TOKEN);
    await $('#peer').waitFor();
    const original=await $('#version').textContent();

    // 状态头已返回，但正文、图像解码或末次复核尚未完成。先核对能否
    // 立即重新读取，再释放旧回调，避免用迟到响应掩盖超期等待。
    const delayed=[];
    for(const phase of ['body','hold','decode','focus','visible','peer']) {
      await setup(phase==='peer'?1:0,phase);
      if(phase==='peer') await $('#peer').selectOption('1');
      else await $('#refresh').click();
      await page.waitForFunction(()=>!!window.release);
      assert.equal(await $('figure img:visible').count(),0);
      assert.equal(await $('#attempt option').count(),0);
      if(phase==='focus' || phase==='visible') {
        await page.evaluate(phase=>{
          const now=Date.now;
          Date.now=()=>now()+16000;
          try {
            if(phase==='focus') window.dispatchEvent(new Event('focus'));
            else document.dispatchEvent(new Event('visibilitychange'));
          } finally {Date.now=now}
        },phase);
      } else await page.clock.fastForward(16000);
      const release=await page.evaluateHandle(()=>window.release);
      if(!await $('#stop').isHidden()) {
        delayed.push(phase);
        await $('#stop').click();
      }
      await cleared();
      await refresh();
      const before=count;
      await release.evaluate(done=>done());
      await release.dispose();
      await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>resolve())));
      assert.equal(count,before);
      assert.equal(await $('#version').textContent(),original);
      assert.equal(await $('figure img:visible').count(),2);
    }
    assert.deepEqual(delayed,[],'Expired reads still waiting '+width+' '+delayed.join(','));
    console.log('PASS',width,'pending authorization, focus, visibility and late response');
    await setup(1);
    await $('#peer').selectOption('1');
    await $('#differences').waitFor();
    assert.equal(await $('figure img:visible').count(),2);
    const before=count;
    await page.clock.setFixedTime(new Date('2025-01-01T00:00:00Z'));
    await page.clock.fastForward(16000);
    await cleared();
    assert.equal(count,before);
    assert.match(await $('#status').textContent(),/到期/);
    console.log('PASS',width,'shorter peer deadline, clock rollback, no polling');

    await setup(1);
    await $('#refresh').click();
    await $('#peer').waitFor();
    await page.clock.fastForward(16000);
    assert(await $('#peer').isHidden());
    assert.equal(await $('#version').textContent(),original);
    assert.equal(await $('figure img:visible').count(),2);

    await setup(0);
    await $('#refresh').click();
    await $('#peer').waitFor();
    await setup(null);
    await $('#slot').selectOption('1');
    await $('#peer').waitFor();
    const newer=await $('#version').textContent();
    assert.notEqual(newer,original);
    await page.clock.fastForward(16000);
    assert.equal(await $('#version').textContent(),newer);
    assert.equal(await $('figure img:visible').count(),2);
    console.log('PASS',width,'menu expires separately, previous deadline cannot erase new selection');

    for(const fault of ['missing','bad']) {
      await setup(1,fault);
      await $('#refresh').click();
      await idle();
      await cleared();
    }
    await setup(1);
    await $('#refresh').click();
    await $('#peer').waitFor();
    await page.clock.fastForward(16000);
    await cleared();
    await refresh();
    assert.equal(await $('#version').textContent(),newer);
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'single expiry, missing or malformed deadline, explicit refresh');
    await page.close();
  }
} finally {await browser.close();}
