import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const directory=resolve(process.argv[2]);
const html=readFileSync(resolve(directory,'adjusted.html'),'utf8');
const browser=await chromium.launch({channel:'msedge',headless:true,args:['--disable-gpu','--disable-background-networking']});
async function resume(width){
  const name=width+'-resume';
  const page=await browser.newPage({viewport:{width,height:850},offline:true,serviceWorkers:'block'});
  page.setDefaultTimeout(6500);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',r=>{errors.push('network');return r.abort();});
  const $=id=>page.locator('#'+id);
  await page.setContent(readFileSync(resolve(directory,name+'.html'),'utf8'));
  await page.waitForFunction(()=>document.querySelector('#pick').options.length===10);
  assert.equal(await $('progress').textContent(),'2 / 10 项');
  assert.equal(await $('pick').inputValue(),'2');
  assert(await $('save').isDisabled());
  await $('pick').selectOption('0');
  assert.match(await $('log').textContent(),/𠮷尾/);
  await $('value').selectOption('墙');
  await $('reason').fill('合成修订 · 实体');
  await $('pick').selectOption('1');
  assert.equal(await $('pick').inputValue(),'0');
  assert.equal(await $('value').inputValue(),'墙');
  assert.equal(await $('reason').inputValue(),'合成修订 · 实体');
  await $('change').click();
  assert.equal(await $('progress').textContent(),'2 / 10 项');
  for(let i=2;i<10;i++){
    assert.equal(await $('pick').inputValue(),String(i));
    await $('reason').fill('合成续写 '+i);
    await $(i===2?'reject':'accept').click();
  }
  assert(await $('draft').isDisabled());
  assert.equal(await $('progress').textContent(),'10 / 10 项');
  await $('pick').selectOption('0');
  assert.match(await $('log').textContent(),/#1 接受.*\n#3 改写 · 墙/);
  const [dl]=await Promise.all([page.waitForEvent('download'),$('save').click()]);
  const output=resolve(directory,name+'.json');
  await dl.saveAs(output);
  await $('copy').setInputFiles(output);
  await $('copy').waitFor({state:'hidden'});
  assert.match(await $('checked').textContent(),/完整记录.*11/);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.deepEqual(errors,[]);
  await page.close();
  console.log('PASS',width,'new page, preserved draft, changed, rejected and accepted');
}

try {
  const widths=[1280,390,320];
  if(process.argv[3]==='resume'){
    for(const width of widths)await resume(width);
  }else for(const width of widths)for(const allow of [false,true]){
    const page=await browser.newPage({viewport:{width,height:850},acceptDownloads:allow,offline:true,serviceWorkers:'block'});
    page.setDefaultTimeout(6500);
    const errors=[];
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*',r=>{errors.push('network');return r.abort();});
    await page.setContent(html);
    const $=id=>page.locator('#'+id);
    const guarded=()=>page.evaluate(()=>!window.dispatchEvent(new Event('beforeunload',{cancelable:true})));
    const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
    const choose=buffer=>$('copy').setInputFiles({name:'copy.json',mimeType:'application/json',buffer});
    async function record(i) {
      await $('reason').fill('仅合成测试 '+i);
      await $('accept').click();
      assert(await guarded());
    }
    async function download(id){
      const [dl]=await Promise.all([page.waitForEvent('download'),$(id).click()]);
      assert(await guarded());
      assert(await $('copy').isVisible());
      assert(await fits());
      if(!allow){
        assert(await dl.failure());
        assert(await guarded());
        return;
      }
      const path=resolve(directory,width+'-'+id+'.json');
      await dl.saveAs(path);
      assert.equal(await dl.failure(),null);
      return readFileSync(path);
    }
    await page.waitForFunction(()=>document.querySelector('#pick').options.length===10);
    assert(!await guarded());
    const rare='𠮷'.repeat(239)+'尾';
    const enter=async text=>{
      await $('reason').fill('');
      await $('reason').focus();
      await page.keyboard.insertText(text);
      assert.equal(await $('reason').inputValue(),text);
    };
    for(const [text,action] of [['测'.repeat(240)+'尾','accept'],[rare+'多','change'],
                               ['第一行\n第二行','reject'],['\uFEFF依据','accept'],['   ','change']]){
      await enter(text);
      await $(action).click();
      assert(await $('draft').isDisabled());
      assert.equal(await $('reason').inputValue(),text);
      assert.match(await $('notice').textContent(),/240 字|单行依据/);
      assert(await guarded());
      assert(await fits());
    }
    await enter(rare);
    await $('accept').click();
    assert(await guarded());
    const draft=await download('draft');
    if(allow){
      assert.equal(JSON.parse(draft.toString('utf8')).events[0].reason,rare);
      const changed=Buffer.from(draft);
      changed[changed.length-1]^=1;
      for(const bad of [changed,Buffer.from('{}')]){
        await choose(bad);
        await page.waitForFunction(()=>document.querySelector('#checked').textContent.includes('未能核对'));
        assert(await guarded());
      }
      await choose(draft);
      await $('copy').waitFor({state:'hidden'});
      assert(!await guarded());
      await $('reason').fill('尚未记录');
      assert(await guarded());
      await $('reason').fill('');
      await enter('  边界可见  ');
      await $('accept').click();
      assert(await guarded());
      const prior=await download('draft');
      await page.evaluate(()=>{
        const original=File.prototype.arrayBuffer;
        File.prototype.arrayBuffer=async function(){
          File.prototype.arrayBuffer=original;
          const bytes=await original.call(this);
          return new Promise(resolve=>{window.release=()=>resolve(bytes);});
        };
      });
      await choose(prior);
      await page.waitForFunction(()=>!!window.release);
      await record(3);
      await page.evaluate(()=>window.release());
      assert(await guarded());
      assert.equal(await $('checked').textContent(),'');
      assert(await $('copy').isHidden());
    }
    for(let i=allow?4:2;i<=10;i++) await record(i);
    const complete=await download('save');
    if(allow){
      await choose(draft);
      assert(await guarded());
      await choose(complete);
      await $('copy').waitFor({state:'hidden'});
      assert(!await guarded());
      assert.match(await $('checked').textContent(),/完整记录.*10/);
    }
    assert.deepEqual(errors,[]);
    console.log('PASS',width,allow?'changed, shorter, stale and exact copies; pending text; draft and final':'cancelled draft and final retain beforeunload guard');
    await page.close();
  }
}finally{await browser.close()}
