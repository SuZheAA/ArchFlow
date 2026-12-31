import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {resolve} from 'node:path';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for(const width of [320,1280]) {
    const page=await browser.newPage({viewport:{width,height:900}});
    const errors=[];
    page.setDefaultTimeout(12000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',r=>{
      if (r.request().url().startsWith(origin+'/') && r.request().method()==='GET') return r.continue();
      errors.push('external or write');
      return r.abort();
    });
    const $=id=>page.locator('#'+id);
    await page.addInitScript(()=>{
      const decode=window.createImageBitmap;
      window.createImageBitmap=async (...args)=>{
        const bitmap=await decode(...args);
        if(window.holdDecode) {
          window.holdDecode=false;
          await new Promise(resolve=>{window.releaseDecode=resolve;});
        }
        return bitmap;
      };
    });
    await page.goto(origin+'/paired#'+process.env.PREVIEW_TOKEN);
    const ready=()=>page.waitForFunction(()=>!document.getElementById('select').disabled&&!document.getElementById('panel').hidden);
    const held=async paired=>{
      await page.evaluate(()=>{window.releaseDecode=null;window.holdDecode=true;});
      if(paired) await $('reference').selectOption('2');
      else await $('retry').click();
      await page.waitForFunction(()=>!!window.releaseDecode);
      assert(await $('panel').isHidden());
    };
    await ready();
    await $('slot').selectOption('4');
    await ready();
    const version=await $('version').textContent();
    const path=origin+'/api/paired/list';
    const clear=async()=>{
      await page.waitForFunction(()=>document.getElementById('status').dataset.failed==='yes');
      assert(await $('panel').isHidden());
      assert(await $('retry').isEnabled());
      for(const id of ['version','digest','recipe','leftVersion','leftDigest','leftRecipe','difference','near','far','coords'])
        assert.equal(await $(id).textContent(),'');
      assert(await page.evaluate(()=>['source','result'].every(id=>
        !document.getElementById(id).getContext('2d').getImageData(0,0,512,512).data.some(Boolean))));
    };
    const recover=async()=>{
      await $('retry').click();
      await ready();
      assert.equal(await $('version').textContent(),version);
    };
    for(const pair of [false,true]) {
      await held(pair);
      let rechecks=0;
      await page.route(path,r=>{rechecks++;return r.fulfill({status:409});},{times:1});
      await page.evaluate(()=>window.releaseDecode());
      await clear();
      assert.equal(rechecks,1);
      await recover();
    }
    console.log('PASS',width,'denial after decode for single and pair, empty canvases, recovery');
    const left=await $('leftVersion').textContent();
    assert.equal(left.length,64);
    for(const fault of ['missing','duplicate','changed','reorder','arm','repeat','fields','keyOrder']) {
      await page.route(path,async r=>{
        const response=await r.fetch();
        const data=await response.json();
        // Even a non-selected call belongs to this fixed batch.
        if(fault==='missing') data.pop();
        if(fault==='duplicate') data[5].version=data[4].version;
        if(fault==='changed') data[5].output_sha256='0'.repeat(64);
        if(fault==='reorder') [data[0],data[1]]=[data[1],data[0]];
        if(fault==='arm') data[0].arm='C';
        if(fault==='repeat') data[5].repeat='cold';
        if(fault==='fields') data[1].other=true;
        if(fault==='keyOrder') data[3]=Object.fromEntries(Object.entries(data[3]).reverse());
        await r.fulfill({response,json:data});
      },{times:1});
      await $('retry').click();
      if(fault==='keyOrder') await ready();
      else await clear();
    }
    assert.equal(await $('leftVersion').textContent(),left);
    console.log('PASS',width,'seven bad indexes rejected and reordered JSON keys accepted');
    await page.clock.install();
    for(const mode of ['cancel','deadline','expired','pagehide','late']) {
      if(mode==='expired') {
        await page.route('**/api/paired/frame?version='+left,async r=>{
          const response=await r.fetch();
          const data=await response.json();
          data.valid_seconds=4;
          await r.fulfill({response,json:data});
        },{times:1});
      }
      await page.evaluate(()=>{
        const original=window.fetch;
        window.pending=null;
        window.fetch=async (url,init)=>{
          if(url!=='/api/paired/list') return original(url,init);
          window.fetch=original;
          const response=await original(url,init);
          const data=await response.json();
          return {ok:true,json:()=>new Promise(resolve=>{
            window.pending={signal:init.signal,finish:()=>resolve(data)};
          })};
        };
        window.oldShow=show();
      });
      await page.waitForFunction(()=>!!window.pending);
      assert(await $('panel').isHidden());
      assert.equal(await $('near').textContent(),'');
      if(mode==='cancel') await $('cancel').click();
      if(mode==='deadline') await page.clock.fastForward(31000);
      if(mode==='expired') await page.clock.fastForward(4500);
      if(mode==='pagehide') await page.evaluate(()=>window.dispatchEvent(new Event('pagehide')));
      if(mode==='late') {
        await page.evaluate(async()=>{
          const now=Date.now;
          Date.now=()=>now()+31000;
          window.pending.finish();
          await window.oldShow;
          Date.now=now;
        });
      }
      assert(await page.evaluate(()=>window.pending.signal.aborted));
      if(mode==='pagehide') assert(await $('panel').isHidden());
      else await clear();
      if(mode==='expired') assert.match(await $('status').textContent(),/到期/);
      if(mode==='deadline' || mode==='late') assert.match(await $('status').textContent(),/超时/);
      await recover();
      await page.evaluate(async()=>{window.pending.finish();await window.oldShow;});
      assert(await $('panel').isVisible());
      assert.equal(await $('leftVersion').textContent(),left);
      assert.equal(await $('version').textContent(),version);
    }
    console.log('PASS',width,'final body cancel, shared deadline, shorter grant, page exit, late callback');
    // 第一帧已经给出期限时，对照帧、摘要及解码仍可能一直没有返回。
    const failures=[];
    for(const wait of ['other','decode','focus','visible','display']) {
      await page.evaluate(wait=>{
        const fetch=window.fetch;
        const now=Date.now;
        window.shift=()=>{Date.now=()=>now()+13000;};
        window.restoreClock=()=>{Date.now=now;};
        window.release=null;
        window.paused=false;
        window.holdDecode=wait==='decode';
        window.releaseDecode=null;
        let frames=0;
        window.fetch=async (url,init)=>{
          const response=await fetch(url,init);
          if(!url.startsWith('/api/paired/frame?')) return response;
          const data=await response.json();
          if(++frames===1) {
            window.firstSignal=init.signal;
            if(wait!=='decode') data.valid_seconds=12;
          } else {
            window.fetch=fetch;
            if(wait==='decode') data.valid_seconds=12;
            if(['other','focus','visible'].includes(wait)) {
              return {ok:true,json:()=>new Promise(resolve=>{
                window.paused=true;
                window.release=()=>resolve(data);
              })};
            }
          }
          return {ok:true,json:async()=>data};
        };
        window.oldShow=show();
      },wait);
      if(wait==='display') await ready();
      else await page.waitForFunction(()=>window.paused || !!window.releaseDecode);
      if(wait==='other' || wait==='decode') await page.clock.fastForward(13000);
      else await page.evaluate(wait=>{
        window.shift();
        if(wait==='visible') document.dispatchEvent(new Event('visibilitychange'));
        else window.dispatchEvent(new Event('focus'));
        window.restoreClock();
      },wait);
      const ended=await page.evaluate(visible=>
        (visible || window.firstSignal.aborted) && document.getElementById('panel').hidden &&
        !document.getElementById('select').disabled &&
        document.getElementById('status').textContent.includes('到期'),wait==='display');
      if(!ended) {
        failures.push(wait);
        if(await $('cancel').isVisible()) await $('cancel').click();
      } else await clear();
      await recover();
      await page.evaluate(async()=>{
        window.release?.();
        window.releaseDecode?.();
        await window.oldShow;
      });
      assert(await $('panel').isVisible());
      assert.equal(await $('version').textContent(),version);
      assert.equal(await $('leftVersion').textContent(),left);
    }
    if(failures.length) console.error('Expired grants still active',width,failures.join(','));
    assert.deepEqual(failures,[]);
    console.log('PASS',width,'known grant ends during peer read and decode, focus and visibility recheck, stale callbacks ignored');
    assert.deepEqual(errors,[]);
    await page.close();
  }
} catch(e) {
  console.error(e.name,e.stack.split('\n').filter(t=>t.includes('.mjs:')).map(t=>t.match(/[\w_]+\.mjs:\d+/)?.[0]));
  process.exitCode=1;
} finally {await browser.close()}
