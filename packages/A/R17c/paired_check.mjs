import {createHash} from 'node:crypto';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
// 在合成帧上另画一个有效像素，或把近点移到同灰度的另一个有效位置。
// 每帧仍可单独读取。只在冷、热两帧对照时出现不一致。
async function alternate(page,data,change){
  const altered=await page.evaluate(async({layer,arm,pins,change})=>{
    const canvas=document.createElement('canvas');
    canvas.width=canvas.height=512;
    const ctx=canvas.getContext('2d');
    const bytes=Uint8Array.from(atob(layer),c=>c.charCodeAt(0));
    const img=await createImageBitmap(new Blob([bytes],{type:'image/png'}));
    ctx.drawImage(img,0,0);
    img.close();
    if(change==='point'){
      const pixels=ctx.getImageData(0,0,512,512).data;
      const near=pins[0];
      for(let i=0;i<pixels.length;i+=4){
        const x=(i/4)%512,y=Math.floor(i/2048);
        if(pixels[i+3]===255 && pixels[i]===near.gray && (x!==near.x || y!==near.y))
          return {pins:[{x,y,gray:near.gray},pins[1]]};
      }
      throw Error('missing alternate point');
    }
    if(ctx.getImageData(250,250,1,1).data[3]!==0) throw Error('fixture');
    ctx.fillStyle=arm==='C'?'rgb(235,35,47)':'rgb(88,88,88)';
    ctx.fillRect(250,250,1,1);
    return {layer:canvas.toDataURL('image/png').split(',')[1]};
  },{layer:data.layer,arm:data.arm,pins:data.pins,change});
  const row={...data,...altered};
  const fields=[row.version,row.sha256,row.source,row.result,row.layer];
  if(row.arm==='D') fields.push(row.pins.map(p=>[p.x,p.y,p.gray]));
  const payload=JSON.stringify(fields);
  row.preview_sha256=createHash('sha256').update(payload).digest('hex');
  return row;
}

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
    const expectFailure=async kind=>{
      await $('#retry').click();
      if(kind.startsWith('mix') || kind.endsWith('Seal')) {
        await page.waitForFunction(()=>!document.querySelector('#retry').matches(':disabled'));
        assert(await $('#panel').isHidden(),kind+' must not be displayed');
      }
      await failed();
    };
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
    // 先测单帧。双帧数值不同会触发另一层检查，不能据此证明单帧验证生效。
    const firstFrame='**/api/paired/frame?version='+initial;
    for(const change of [
      x=>{x.seed=42.5}, x=>{x.seed=-1}, x=>{x.seed=2**53},
      x=>{x.seconds=-1}, x=>{x.allocated_mib=-0.1},
      x=>{x.recipe.planned_steps=2**53}, x=>{x.steps=0}
    ]) {
      await page.route(firstFrame,async r=>{
        const response=await r.fetch();
        const json=await response.json();
        change(json);
        await r.fulfill({response,json});
      },{times:1});
      await expectFailure('numeric');
      assert.deepEqual(await pixels(),[0,0]);
      for(const id of ['numbers','recipe','version','digest']) assert.equal(await $('#'+id).textContent(),'');
      await $('#retry').click();
      await ready();
      assert.equal(await $('#version').textContent(),initial);
    }
    await page.route(firstFrame,async r=>{
      const response=await r.fetch();
      const json=await response.json();
      await r.fulfill({response,json:{...json,seconds:0,allocated_mib:0}});
    },{times:1});
    await $('#retry').click();
    await ready();
    assert((await $('#numbers').textContent()).includes('原耗时 0 秒 · 原分配显存峰值 0 MiB'));
    await $('#retry').click();
    await ready();
    console.log('PASS',width,'invalid numbers cleared, rounded zeros accepted, valid frame recovered');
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
    // 每帧有自己的图像摘要。同一分支内的图层与深度点还必须跨帧一致。
    for(const [slot,ref,change] of [[3,2,'edge'],[5,4,'depth'],[5,4,'point']]){
      await $('#slot').selectOption(String(slot));
      await ready();
      await compare(String(ref));
      await page.route('**/api/paired/frame?version='+versions[ref],async r=>{
        const res=await r.fetch();
        const data=await res.json();
        const row=await alternate(page,data,change);
        if(change==='point') assert.notDeepEqual(row.pins,data.pins);
        else assert.notEqual(row.layer,data.layer);
        return r.fulfill({response:res,json:row});
      },{times:1});
      await expectFailure('mixCondition');
      assert.deepEqual(await pixels(),[0,0]);
      for(const id of ['version','leftVersion','recipe','leftRecipe','difference','near','far'])
        assert.equal(await $('#'+id).textContent(),'');
      await $('#retry').click();
      await ready();
      assert.equal(await $('#version').textContent(),versions[slot]);
      assert.equal(await $('#leftVersion').textContent(),versions[ref]);
      console.log('PASS',width,change,'cold/warm mismatch cleared, same pair recovered');
    }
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
    for(const kind of ['mixLayer','mixResult','version','sha256','seed','source','result','expiry','denied','prompt_version','branch','strength','revision','weight']) {
      await page.route('**/api/paired/frame?version='+versions[2],async r=>{
        if(kind==='denied') return r.fulfill({status:409,body:''});
        const res=await r.fetch();
        const data=await res.json();
        if(kind==='mixLayer') data.layer=data.source;
        else if(kind==='mixResult') data.result=data.source;
        else if(kind==='expiry') data.valid_seconds=1;
        else if(kind==='seed') data.seed++;
        else if(kind==='prompt_version') data.recipe.prompt_version='1'.repeat(64);
        else if(kind==='branch') data.recipe.control.model=data.recipe.control.model.replace('canny','depth');
        else if(kind==='strength') data.recipe.strength=0.5;
        else if(kind==='weight') data.recipe.control.scale=0.5;
        else if(kind==='revision') data.recipe.base+='x';
        else data[kind]='AA==';
        return r.fulfill({response:res,json:data});
      },{times:1});
      await expectFailure(kind);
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
      // 单帧查看时只移动同灰度的近点，保留原回执摘要。
      const shifted=await alternate(page,data,'point');
      assert.notDeepEqual(shifted.pins,data.pins);
      return r.fulfill({response,json:{...data,pins:shifted.pins}});
    },{times:1});
    await $('#retry').click();
    await failed();
    assert(await $('#pinPanel').isHidden());
    assert.deepEqual(await pixels(),[0,0]);
    await $('#retry').click();
    await ready();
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
    for(const kind of ['mixSource','mixResult','missingSeal','wrongSeal','wrong','broken','expired','error']) {
      await page.route('**/api/paired/frame?*',async r=>{
        if(kind==='error')return r.fulfill({status:409,body:''});
        const res=await r.fetch();
        const data=await res.json();
        if(kind==='mixSource') data.source=data.result;
        if(kind==='mixResult') data.result=data.source;
        if(kind==='missingSeal') delete data.preview_sha256;
        if(kind==='wrongSeal') data.preview_sha256='0'.repeat(64);
        if(kind==='wrong')data.version='0'.repeat(64);
        if(kind==='broken') {
          // 即使传输摘要一致，仍须拒绝无法解码的图片。
          data.result='AA==';
          const payload=JSON.stringify([data.version,data.sha256,data.source,data.result,data.layer]);
          data.preview_sha256=createHash('sha256').update(payload).digest('hex');
        }
        if(kind==='expired')data.valid_seconds=1;
        return r.fulfill({response:res,json:data});
      },{times:1});
      await expectFailure(kind);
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
    // 首次读取索引停在响应体，模拟传输层在取消后仍可能返回旧内容。
    await page.addInitScript(()=>{
      const fetchOriginal=window.fetch;
      window.pauseRead=target=>{
        window.deferred=null;
        window.fetch=async (url,init)=>{
          if(!String(url).includes(target)) return fetchOriginal(url,init);
          window.fetch=fetchOriginal;
          const response=await fetchOriginal(url,init);
          const data=await response.json();
          return {ok:true,json:()=>new Promise(done=>{
            window.deferred={signal:init.signal,finish:()=>done(data)};
          })};
        };
      };
      window.pauseRead('/api/paired/list');
    });
    await page.reload();
    const pending=()=>page.waitForFunction(()=>!!window.deferred);
    await pending();
    assert(await $('#retry').isDisabled());
    assert(await $('#cancel').isVisible());
    await $('#cancel').focus();
    await page.keyboard.press('Enter');
    await failed();
    const stopped=async()=>{
      assert(await page.evaluate(()=>window.deferred.signal.aborted));
      assert(await $('#cancel').isHidden());
      assert(await $('#retry').isEnabled());
      assert.equal(await page.evaluate(()=>document.activeElement.id),'retry');
      assert.deepEqual(await pixels(),[0,0]);
      assert(await $('#panel').isHidden());
    };
    await stopped();
    assert.match(await $('#status').innerText(),/停止读取/);
    await $('#retry').click();
    await ready();
    await page.evaluate(()=>window.deferred.finish());
    assert.equal(await $('#version').textContent(),versions[0]);
    // 当前输出成功，第二份帧读取迟迟未完成。期限适用于整个操作。
    await page.clock.install();
    await page.evaluate(v=>window.pauseRead('version='+v),versions[1]);
    await $('#reference').selectOption('1');
    await pending();
    await page.clock.fastForward(31000);
    await failed();
    await stopped();
    assert.match(await $('#status').innerText(),/超时/);
    assert.equal(await $('#reference').inputValue(),'1');
    await $('#retry').click();
    await ready();
    assert.equal(await $('#leftVersion').textContent(),versions[1]);
    await $('#slot').selectOption('4');
    await ready();
    await page.evaluate(()=>window.deferred.finish());
    await page.evaluate(()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done))));
    assert.equal(await $('#version').textContent(),versions[4]);
    assert.equal(await $('#reference').inputValue(),'input');
    assert(await $('#leftInfo').isHidden());
    assert(await $('#cancel').isHidden());
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    // 页面恢复时，响应正文可能先于到期计时器完成。不能短暂展示过期的一帧。
    await page.evaluate(v=>window.pauseRead('version='+v),versions[4]);
    await $('#retry').click();
    await pending();
    await page.evaluate(()=>{
      window.realNow=Date.now;
      Date.now=()=>window.realNow()+31000;
      window.deferred.finish();
    });
    await page.waitForFunction(()=>!document.getElementById('retry').matches(':disabled'));
    await page.evaluate(()=>{Date.now=window.realNow});
    await stopped();
    assert.match(await $('#status').innerText(),/超时/);
    await page.evaluate(v=>window.pauseRead('version='+v),versions[4]);
    await $('#retry').click();
    await pending();
    await page.evaluate(()=>{
      window.dispatchEvent(new Event('pagehide'));
      window.deferred.finish();
    });
    assert(await page.evaluate(()=>window.deferred.signal.aborted));
    assert(await $('#cancel').isHidden());
    assert.deepEqual(await pixels(),[0,0]);
    await $('#retry').click();
    await ready();
    assert.equal(await $('#version').textContent(),versions[4]);
    // 仅模拟本页的时间。系统时钟回拨时，已耗用的显示时间不能退回。
    const leaks=[];
    const cleared=async kind=>{
      await page.waitForFunction(()=>!document.getElementById('retry').matches(':disabled'));
      if(await $('#panel').isVisible()) leaks.push(kind);
      else {
        await failed();
        assert.deepEqual(await pixels(),[0,0]);
        for(const id of ['version','leftVersion','digest','leftDigest','recipe','leftRecipe','difference'])
          assert.equal(await $('#'+id).textContent(),'');
      }
    };
    const rewind=()=>page.evaluate(()=>{
      window.wallBefore=Date.now;
      Date.now=()=>window.wallBefore()-60000;
    });
    const recover=async()=>{
      await page.evaluate(()=>{Date.now=window.wallBefore});
      await $('#retry').click();
      await ready();
    };
    // 对照帧仅剩 1 秒，此时当前帧仍有效。响应迟到时，不能展示任一侧。
    const short=async()=>{
      await page.route('**/api/paired/frame?version='+versions[1],async r=>{
        const response=await r.fetch();
        const data=await response.json();
        data.valid_seconds=1;
        return r.fulfill({response,json:data});
      },{times:1});
      await page.evaluate(v=>window.pauseRead('version='+v),versions[1]);
    };
    await short();
    await $('#reference').selectOption('1');
    await pending();
    await rewind();
    await page.clock.fastForward(1100);
    await page.evaluate(()=>window.deferred.finish());
    await cleared('late');
    await recover();
    // 响应仍有效时可正常显示，但后续清屏定时器也不能被回拨延长。
    await short();
    await $('#retry').click();
    await pending();
    await rewind();
    await page.evaluate(()=>window.deferred.finish());
    await ready();
    await page.clock.fastForward(1100);
    await cleared('timer');
    await recover();
    // 标签恢复时，先执行可见性回调、后执行延迟的计时器。
    await rewind();
    await page.evaluate(()=>{
      const saved=Object.getOwnPropertyDescriptor(performance,'now');
      const now=performance.now.bind(performance);
      performance.now=()=>now()+901000;
      document.dispatchEvent(new Event('visibilitychange'));
      if(saved) Object.defineProperty(performance,'now',saved);
      else delete performance.now;
    });
    await cleared('resume');
    await recover();
    assert.equal(await $('#leftVersion').textContent(),versions[1]);
    assert.equal(await $('#version').textContent(),versions[4]);
    if(leaks.length) console.log('MISMATCH',width,leaks.join(','));
    assert.deepEqual(leaks,[]);
    console.log('PASS',width,'clock rollback, late pair, timer and resume, first index cancel, second output deadline, retry, pagehide, overdue and late bodies ignored');
    assert.deepEqual(errors,[]);
    console.log('PASS',width,'swapped images, missing or wrong seal, overlapping reads, keyboard retry, six versions, paired outputs, recipe checks, left failures, depth pins, overlays, zoom, failed reads, expiry, retry, no writes');
    await page.close();
  }
} catch(e) {
  console.error(e.name,e.stack.split('\n').filter(t=>t.includes('paired_check.mjs:')).map(t=>t.match(/paired_check.mjs:\d+/)?.[0]));
  process.exitCode=1;
} finally {await browser.close()}
