import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
try {
  const page=await browser.newPage({viewport:{width:1280,height:900},serviceWorkers:'block'});
  page.setDefaultTimeout(12000);
  const errors=[];
  const $=id=>page.locator('#'+id);
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',r=>{
    const req=r.request();
    if(req.method()==='GET' && (req.url().startsWith(origin+'/')||req.url().startsWith('blob:')))
      return r.continue();
    if(req.method()==='POST' && req.url()===origin+'/api/studio/edges') return r.continue();
    errors.push('unexpected request');
    return r.abort();
  });
  await page.addInitScript(()=>{
    const decode=HTMLImageElement.prototype.decode;
    window.urls=new Set();
    const create=URL.createObjectURL,revoke=URL.revokeObjectURL;
    URL.createObjectURL=blob=>{
      const url=create(blob);
      window.urls.add(url);
      return url;
    };
    URL.revokeObjectURL=url=>{window.urls.delete(url);revoke(url);};
    HTMLImageElement.prototype.decode=async function(){
      await decode.call(this);
      if(this.id==='edgeImage' && window.pauseImage) {
        window.pauseImage=false;
        await new Promise(resolve=>{window.release=resolve;});
      }
    };
  });
  const read=async(path,extra={})=>page.request.get(origin+'/api/studio/'+path,{
    maxRedirects:0,headers:{'X-Preview':process.env.PREVIEW_TOKEN,...extra}
  });
  const ready=async()=>{
    await $('image').waitFor();
    assert(await $('reload').isEnabled());
    assert(await $('confirm').isEnabled());
    assert.equal(await page.evaluate(()=>window.urls.size),1);
  };
  const pause=async(index,mode)=>{
    if(await $('source').inputValue()!==index) await $('source').selectOption(index);
    await ready();
    await $('edgeMode').selectOption(mode);
    await page.evaluate(()=>{window.release=null;window.pauseImage=true;});
    await page.locator('#edges button').click();
    await page.waitForFunction(()=>!!window.release);
    assert(await $('edgeResult').isHidden() && await $('confirm').isDisabled());
  };
  const resume=()=>page.evaluate(()=>window.release());
  const revoke=async(kind,index)=>{
    const path='source?index='+index;
    assert.equal((await read(path)).status(),200);
    assert.equal((await read('sources',{'X-Fixture':kind})).status(),200);
    assert.equal((await read(path)).status(),409);
  };
  await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
  await ready();
  const host=await $('host').textContent();
  assert.deepEqual(await $('source option').allTextContents(),['视图 1 · 提示 v1','视图 1 · 提示 v2','视图 2 · 提示 v1']);
  await page.locator('#edgePanel summary').first().click();
  const blocked=async reason=>{
    await page.waitForFunction(s=>document.getElementById('edgeStatus').textContent.includes(s),reason);
    assert(await $('edgeResult').isHidden() && await $('image').isHidden());
    for(const id of ['image','edgeImage']) assert.equal(await $(id).getAttribute('src'),null);
    for(const id of ['edgeHash','prompt','host']) assert.equal(await $(id).textContent(),'');
    assert(await $('confirm').isDisabled() && await $('submit').isDisabled());
    assert(await $('reload').isEnabled() && await $('stopEdges').isHidden());
    assert.equal(await page.evaluate(()=>window.urls.size),0);
  };
  const reload=async()=>{await $('reload').click();await ready();};
  await pause('0','overlay');
  await $('stopEdges').press('Enter');
  await blocked('已停止');
  assert(await $('reload').evaluate(e=>document.activeElement===e));
  await $('source').selectOption('1');
  await ready();
  await $('edgeMode').selectOption('edges');
  await page.locator('#edges button').click();
  await $('edgeResult').waitFor();
  const hash=await $('edgeHash').textContent();
  assert.match(hash,/^[0-9a-f]{64}$/);
  await resume();
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))));
  assert.equal(await $('edgeHash').textContent(),hash);
  assert.equal(await page.evaluate(()=>window.urls.size),2);
  assert((await $('edgeLabel').textContent()).includes('平行'));
  console.log('PASS',host,'cancel then switch with late decode');
  await pause('0','edges');
  await page.evaluate(()=>{
    window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));
    window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}));
  });
  await ready();
  await resume();
  assert(await $('edgeResult').isHidden());
  assert(await $('stopEdges').isHidden());
  console.log('PASS',host,'leave then restore');
  await pause('0','overlay');
  await page.evaluate(()=>{
    const now=Date.now;
    Date.now=()=>now()+31000;
    window.resetClock=()=>{Date.now=now;};
  });
  await resume();
  await blocked('超时');
  await page.evaluate(()=>window.resetClock());
  await reload();
  console.log('PASS',host,'elapsed during decode');
  for(const kind of ['stamp','expiry','body']){
    await pause('0','edges');
    await page.evaluate(kind=>{
      const json=Response.prototype.json;
      Response.prototype.json=async function(){
        const value=await json.call(this);
        if(new URL(this.url).pathname==='/api/studio/source'){
          Response.prototype.json=json;
          if(kind==='stamp') value.prompt+=' changed';
          if(kind==='body') await new Promise(resolve=>{window.releaseBody=resolve;});
        }
        return value;
      };
      if(kind==='expiry'){
        const get=Headers.prototype.get;
        Headers.prototype.get=function(key){
          if(key.toLowerCase()==='x-source-expires-ms'){
            Headers.prototype.get=get;
            return '1';
          }
          return get.call(this,key);
        };
      }
    },kind);
    await resume();
    if(kind==='body'){
      await page.waitForFunction(()=>!!window.releaseBody);
      assert(await $('edgeResult').isHidden());
      await $('stopEdges').click();
    }
    await blocked(kind==='body'?'已停止':'未能核验');
    await reload();
    if(kind==='body') await page.evaluate(()=>window.releaseBody());
    console.log('PASS',host,kind,'final source guarded');
  }
  for(const [kind,index,mode] of [['parent','0','overlay'],['original','2','edges']]){
    await pause(index,mode);
    await revoke(kind,index);
    await resume();
    await blocked('未能核验');
    console.log('PASS',host,kind,mode,'409 blocked before display');
  }
  await $('source').selectOption('1');
  await ready();
  await page.locator('#edges button').click();
  await $('edgeResult').waitFor();
  assert.equal(await $('edgeHash').textContent(),hash);
  assert.deepEqual(errors,[]);
  console.log('PASS',host,'unaffected projection');
} finally {await browser.close();}
