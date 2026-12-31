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
      if(this.id==='image' && window.pauseImage) {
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
  const pause=async index=>{
    await page.evaluate(()=>{window.release=null;window.pauseImage=true;});
    if(await $('source').inputValue()===index) await $('reload').click();
    else await $('source').selectOption(index);
    await page.waitForFunction(()=>!!window.release);
    assert(await $('image').isHidden() && await $('confirm').isDisabled());
    assert.equal(await $('prompt').textContent(),'');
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
  const cleared=async()=>{
    await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    for(const id of ['host','sha','prompt','meta']) assert.equal(await $(id).textContent(),'');
    for(const id of ['seed','submit','confirm']) assert(await $(id).isDisabled());
    assert(await $('image').isHidden());
    assert.equal(await $('image').getAttribute('src'),null);
    assert.equal(await $('confirm').isChecked(),false);
    assert.equal(await page.evaluate(()=>window.urls.size),0);
    assert(await $('revision').isHidden() && await $('open').isHidden());
  };
  const path=origin+'/api/studio/source?index=0';
  async function change(kind) {
    await pause('0');
    await page.route(path,async r=>{
      const response=await r.fetch({maxRedirects:0});
      const data=await response.json();
      const headers=response.headers();
      if(kind==='prompt') data.prompt+=' changed';
      if(kind==='version') data.version++;
      if(kind==='parent') data.parents[0].version='0'.repeat(64);
      if(kind==='seed') data.seed++;
      if(kind==='digest') data.sha256='0'.repeat(64);
      if(kind==='configuration') data.configuration='1'.repeat(64);
      if(kind==='permission') delete headers['x-source-expires-ms'];
      if(kind==='short') headers['x-source-expires-ms']=String(Date.now()+60000);
      if(kind==='expired') headers['x-source-expires-ms']=String(Date.now()-10);
      await r.fulfill({response,json:data,headers});
    },{times:1});
    await resume();
    await cleared();
    assert.match(await $('note').textContent(),/无法核对/);
  }
  for(const kind of ['version','prompt','parent','seed','configuration','digest','permission','short','expired'])
    await change(kind);
  console.log('PASS',host,'nine metadata and deadline mutations rejected');
  await pause('0');
  await page.route(path,async r=>{
    const response=await r.fetch({maxRedirects:0});
    const data=await response.json();
    await r.fulfill({response,json:Object.fromEntries(Object.entries(data).reverse())});
  },{times:1});
  await resume();
  await ready();
  console.log('PASS',host,'reordered fields accepted');

  for(const mode of ['cancel','timeout','exit','focus','visible']) {
    await pause('0');
    await page.evaluate(mode=>{
      const request=window.fetch.bind(window);
      window.finalBody=null;
      window.fetch=async(path,opts)=>{
        const response=await request(path,opts);
        if(!path.startsWith('/api/studio/source?')) return response;
        window.fetch=request;
        const data=await response.json();
        window.lastSignal=opts.signal;
        const headers=new Headers(response.headers);
        if(mode==='focus' || mode==='visible')
          headers.set('X-Source-Expires-Ms',String(Date.now()+12000));
        const pending=new Response(null,{status:response.status,headers});
        pending.json=()=>new Promise(resolve=>{window.finalBody=()=>resolve(data);});
        return pending;
      };
    },mode);
    await resume();
    await page.waitForFunction(()=>!!window.finalBody);
    assert(await $('image').isHidden() && await $('confirm').isDisabled());
    if(mode==='cancel') {
      await $('stopSource').focus();
      await page.keyboard.press('Enter');
    } else if(mode==='exit') {
      await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
    } else if(mode==='focus' || mode==='visible') {
      // 已收到更短期限，正文仍被扣住。恢复交互时应立即释放旧图并解锁。
      await page.evaluate(mode=>{
        const now=Date.now;
        Date.now=()=>now()+13000;
        try {
          if(mode==='focus') window.dispatchEvent(new Event('focus'));
          else document.dispatchEvent(new Event('visibilitychange'));
        } finally {Date.now=now}
      },mode);
      assert(await page.evaluate(()=>window.lastSignal.aborted),'known deadline should stop '+mode);
    } else {
      await page.evaluate(()=>{
        const now=Date.now.bind(Date);
        Date.now=()=>now()+31000;
        window.finalBody();
        window.restoreClock=()=>{Date.now=now;};
      });
    }
    await cleared();
    assert(await page.evaluate(()=>window.lastSignal.aborted));
    if(mode==='timeout') {
      assert.match(await $('note').textContent(),/超时/);
      await page.evaluate(()=>window.restoreClock());
    }
    if(mode==='exit') await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
    else await $('reload').click();
    await ready();
    await $('source').selectOption('2');
    await ready();
    const before=await $('prompt').textContent();
    await page.evaluate(async()=>{
      window.finalBody();
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    });
    assert.equal(await $('prompt').textContent(),before);
    assert.match(await $('meta').textContent(),/v2/);
    await $('source').selectOption('0');
    await ready();
    console.log('PASS',host,mode,'final response ignored after template switch');
  }
  await page.setViewportSize({width:390,height:844});
  for(const [kind,index] of [['parent','0'],['original','2']]) {
    await pause(index);
    await revoke(kind,index);
    await resume();
    await cleared();
    assert.match(await $('note').textContent(),/无法核对/);
    await $('source').selectOption('1');
    await ready();
    assert.match(await $('host').textContent(),/平行/);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    console.log('PASS',host,kind,'source 409 blocked before display, independent view usable');
  }
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
