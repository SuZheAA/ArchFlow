import {createRequire} from 'node:module';
import {createHash} from 'node:crypto';
import {tmpdir} from 'node:os';
import {readFileSync,mkdtempSync,writeFileSync,unlinkSync,rmdirSync} from 'node:fs';
import {resolve} from 'node:path';
import {pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const file=pathToFileURL(resolve(process.argv[2]));
const html=readFileSync(file,'utf8');
const hash=val=>createHash('sha256').update(JSON.stringify(val)).digest('hex');
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
const errors=[];
let url=file.href;
try {
  const page=await browser.newPage({acceptDownloads:true,serviceWorkers:'block'});
  const $=id=>page.locator('#'+id);
  page.setDefaultTimeout(8000);
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',r=>{
    if(r.request().url()===url && r.request().method()==='GET') return r.continue();
    errors.push('unexpected request');
    return r.abort();
  });
  async function fresh() {
    await page.goto('about:blank');
    await page.goto(file.href);
    await $('content').waitFor();
    assert.equal(await $('count').textContent(),'0 / 3 已记录');
  }
  async function save() {
    const event=page.waitForEvent('download');
    await $('save').click();
    const download=await event;
    assert.match(download.suggestedFilename(),/^R07b-(RH|SU)-(P|O)-(clay|tide)-[0-9a-f]{10}\.json$/);
    return JSON.parse(readFileSync(await download.path(),'utf8'));
  }
  async function load(value,ok=false) {
    const raw=typeof value==='string'?value:JSON.stringify(value);
    await $('notice').evaluate(e=>{e.textContent='';});
    await $('load').setInputFiles({name:'exercise.json',mimeType:'application/json',buffer:Buffer.from(raw)});
    await page.waitForFunction(()=>document.querySelector('#notice').textContent.length>0);
    assert.equal((await $('notice').textContent()).startsWith(ok?'已恢复':'未导入'),true);
  }
  const fits=async()=>assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  for(const width of [1280,390]) {
    await page.setViewportSize({width,height:880});
    await fresh();
    await page.locator('summary').click();
    const saved=[];
    for(const code of ['RH-P','RH-O','SU-P','SU-O']) {
      await $('view').selectOption(code);
      for(const name of ['clay','tide']) {
        await $('palette').selectOption(name);
        assert((await $('status').textContent()).includes(code));
        assert((await $('trace').textContent()).includes('R07b-palette-practice-v1'));
        assert.equal(await $('count').textContent(),'0 / 3 已记录');
        await fits();
        await $('half').click();
        await $('mix').press('ArrowRight');
        assert.equal(await $('mix').inputValue(),'51');
        await $('before').click();
        assert(await $('right').isHidden());
        await $('after').click();
        assert(await $('left').isHidden());
        await $('zoom').click();
        assert.equal(await $('zoom').getAttribute('aria-pressed'),'false');
        for(const id of ['parent','proof']) {
          assert.equal(await $(id).evaluate(async img=>{await img.decode();return img.style.width;}),'100%');
        }
        await $('zoom').click();
        await $('mass').selectOption('无法判断');
        assert.equal(await $('count').textContent(),'0 / 3 已记录');
        await $('massNote').fill('合成检查 '+code+name);
        assert.equal(await $('count').textContent(),'1 / 3 已记录');
        const part=await save();
        assert.equal(part.sha256,hash(part.data));
        assert.equal(part.data.case,code);
        assert.equal(part.data.palette,name);
        saved.push(part);
        await $('frameNote').fill('两行\n文本');
        await $('frame').selectOption('保留');
        await $('style').selectOption('有偏差');
        await $('styleNote').fill('练习记录');
        assert.equal(await $('count').textContent(),'3 / 3 已记录');
        await load(part);
        assert.equal(await $('count').textContent(),'3 / 3 已记录');
      }
      const [a,b]=saved.slice(-2);
      assert.equal(a.data.parent,b.data.parent);
      assert.notEqual(a.data.output,b.data.output);
      assert.notEqual(a.data.reference,b.data.reference);
    }
    assert.equal(new Set(saved.map(x=>x.data.id)).size,8);
    await $('view').selectOption('RH-P');
    await $('palette').selectOption('clay');
    assert.equal(await $('frameNote').inputValue(),'两行\n文本');
    assert.equal(await $('massNote').inputValue(),'合成检查 RH-Pclay');
    const all=await save();
    await fresh();
    await load(saved[1]);
    await load(saved[2]);
    await load('{');
    await load('x'.repeat(16385));
    await load({...all,sha256:'0'.repeat(64)});
    for(const change of [
      d=>{d.fields[2][0]='保留';},d=>{d.fields[1][1]='a'.repeat(181);},
      d=>{d.fields[0][1]='a\u0000';},d=>{d.output=d.parent;},
      d=>{d.axes.reverse();},d=>{d.extra=true;},d=>{d.fields.pop();}
    ]) {
      const data=structuredClone(all.data);
      change(data);
      await load({data,sha256:hash(data)});
    }
    assert.equal(await $('count').textContent(),'0 / 3 已记录');
    // 切回原组也不能让上次选择的文件在稍后覆盖页面。
    await page.evaluate(()=>{
      const text=File.prototype.text;
      File.prototype.text=async function(){
        File.prototype.text=text;
        const data=await text.call(this);
        return new Promise(resolve=>{window.resume=()=>resolve(data);});
      };
    });
    await $('load').setInputFiles({name:'pause.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(all))});
    await page.waitForFunction(()=>!!window.resume);
    await $('palette').selectOption('tide');
    await $('palette').selectOption('clay');
    await page.evaluate(async()=>{
      window.resume();
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
    });
    assert.equal(await $('count').textContent(),'0 / 3 已记录');
    await load(saved[0],true);
    assert.equal(await $('count').textContent(),'1 / 3 已记录');
    await fresh();
    await load(all,true);
    assert.equal(await $('count').textContent(),'3 / 3 已记录');
    assert.deepEqual(await save(),all);
    console.log('PASS',width,'8 pairs, keyboard, full frame, independent axes, export, restore and rejection');
  }
  const original=await $('data').textContent();
  for(const edit of [
    b=>{b.rows[0].spec.counts[0]++;},
    b=>{b.rows[0].spec.purpose='other';},
    b=>{b.rows[0].spec.reference=b.rows[1].spec.reference;},
    b=>{b.rows.reverse();b.rows[0]=b.rows[1];},
    b=>{const s=b.rows[0].spec;b.images[s.output]=b.images[s.parent];}
  ]) {
    const bundle=JSON.parse(original);
    edit(bundle);
    await page.goto('about:blank');
    const dir=mkdtempSync(resolve(tmpdir(),'archflow-style-'));
    const doc=resolve(dir,'changed.html');
    assert(html.includes(original));
    writeFileSync(doc,html.replace(original,JSON.stringify(bundle)),{flag:'wx'});
    try {
      url=pathToFileURL(doc).href;
      await page.goto(url);
      await page.getByText(/无法核对离线图像/).waitFor();
      assert(await $('content').isHidden() && await $('view').isDisabled());
    } finally {
      unlinkSync(doc);
      rmdirSync(dir);
    }
  }
  assert.deepEqual(errors,[]);
  console.log('PASS metadata, purpose, reference, duplicates and bytes rejected; no external requests');
} finally {await browser.close();}
