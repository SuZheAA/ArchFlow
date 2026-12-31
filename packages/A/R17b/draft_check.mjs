import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const [port]=process.argv.slice(2);
const origin='http://127.0.0.1:'+port;
const browser=await chromium.launch({channel:process.env.ARCHFLOW_BROWSER || 'msedge',args:['--disable-gpu']});
try {
  for (const width of [320,1280]) {
    const page=await browser.newPage({viewport:{width,height:900}});
    const errors=[];
    page.setDefaultTimeout(14000);
    page.on('pageerror',e=>errors.push(e.name));
    await page.route('**/*', r=>{
      const url=r.request().url();
      if(url.startsWith('blob:') || (url.startsWith(origin+'/') && r.request().method()==='GET')) return r.continue();
      if(['sdxl-draft','sdxl-inputs','edges','sdxl-canny'].some(p=>url===origin+'/api/studio/'+p) &&
         r.request().method()==='POST') return r.continue();
      errors.push('external or write');
      return r.abort();
    });
    const $=s=>page.locator(s);
    await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
    await $('#image').waitFor();
    const host=await $('#host').textContent();
    const check=async()=>{
      const end=page.waitForResponse(r=>r.url()===origin+'/api/studio/sdxl-draft');
      await $('#checkPlan').click();
      await end;
      await $('#source').waitFor();
      await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    };
    await $('#planPanel summary').click();
    await check();
    await $('#planResult').waitFor();
    const field=page.getByRole('spinbutton',{name:'引导系数'});
    const bg=async node=>node.evaluate(e=>getComputedStyle(e).backgroundColor);
    assert.equal(await bg(field),await bg($('#steps')));
    assert.equal(await $('#seed').getAttribute('aria-describedby'),'seedNotice');
    assert((await $('#seedNotice').textContent()).includes('清空'));
    const first=await $('#planDigest').textContent();
    assert.equal(first.length,64);
    assert((await $('#planSettings').textContent()).includes('20（默认）'));
    assert((await $('#planStatus').textContent()).includes('77 / 77'));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const inspect=async()=>{
      const end=page.waitForResponse(r=>r.url()===origin+'/api/studio/sdxl-inputs');
      await $('#checkInputs').click();
      await end;
      await page.waitForFunction(()=>!document.getElementById('reload').disabled);
      return end;
    };
    const cpuReply=await (await inspect()).json();
    assert((await $('#cpuStatus').textContent()).includes('12 / 20'));
    assert.equal((await $('#cpuDigest').textContent()).length,64);
    assert.match(cpuReply.record.tensor_sha256,/^[0-9a-f]{64}$/);
    assert.notEqual(cpuReply.record.tensor_sha256,'3'.repeat(64));
    assert.equal(await $('#cpuTensor').textContent(),cpuReply.record.tensor_sha256);
    assert.equal(await $('#cpuDigest').textContent(),cpuReply.record.receipt_sha256);
    await $('#edgePanel > summary').click();
    const edges=async()=>{
      await $('#edges button').click();
      await $('#edgeImage').waitFor();
      await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    };
    const pair=async()=>{
      const end=page.waitForResponse(r=>r.url()===origin+'/api/studio/sdxl-canny');
      await $('#checkControl').click();
      await end;
      await page.waitForFunction(()=>!document.getElementById('reload').disabled);
      return end;
    };
    assert(await $('#checkControl').isDisabled());
    await edges();
    const controlReply=await (await pair()).json();
    assert.match(controlReply.record.tensor_sha256,/^[0-9a-f]{64}$/);
    assert.notEqual(controlReply.record.tensor_sha256,'2'.repeat(64));
    assert.equal(await $('#controlTensor').textContent(),controlReply.record.tensor_sha256);
    assert.equal(await $('#controlDigest').textContent(),controlReply.record.receipt_sha256);
    assert((await $('#controlStatus').textContent()).includes('100 / 200'));
    assert.equal((await $('#controlDigest').textContent()).length,64);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#edgeLow').fill('50');
    assert(await $('#checkControl').isDisabled());
    assert.equal(await $('#controlDigest').textContent(),'');
    await edges();
    await pair();
    assert((await $('#controlStatus').textContent()).includes('50 / 200'));
    const paired=await $('#savedControl').inputValue();
    assert(paired.startsWith('AFC1|50|200|') && paired.endsWith(await $('#savedPlan').inputValue()));
    const resumePair=async text=>{
      await $('#priorPlan').fill(text);
      await $('#restorePlan').click();
      await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    };
    await $('#edgeLow').fill('100');
    assert.equal(await $('#savedControl').inputValue(),'');
    for(const bad of [paired.replace('|50|','|050|'),paired.replace('|50|','|200|'),paired+'x',paired.slice(0,152)]) {
      await resumePair(bad);
      assert(await $('#planResult').isHidden());
      assert.equal(await $('#edgeLow').inputValue(),'100');
    }
    await page.reload();
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    await $('#edgePanel > summary').click();
    assert.equal(await $('#savedControl').inputValue(),'');
    const parts=paired.split('|');
    for(const pos of [3,4,5,-1]) {
      const copy=[...parts];
      if(pos!==-1) copy[pos]=(copy[pos][0]==='0'?'1':'0')+copy[pos].slice(1);
      await resumePair(copy.join('|'));
      assert.equal(await $('#edgeLow').inputValue(),'50');
      assert(await $('#edgeResult').isHidden());
      assert(await $('#cpuDetails').isHidden());
      assert.equal(await $('#savedControl').inputValue(),'');
      await inspect();
      await edges();
      await pair();
      if(pos===-1) {
        assert.equal(await $('#savedControl').inputValue(),paired);
        assert((await $('#controlStatus').textContent()).includes('逐项一致'));
      } else {
        assert(await $('#controlDetails').isHidden());
        assert.equal(await $('#savedControl').inputValue(),'');
        assert((await $('#controlStatus').textContent()).includes('不一致'));
      }
    }
    await $('#strength').fill('0.55');
    assert(await $('#checkControl').isDisabled());
    assert.equal(await $('#controlDigest').textContent(),'');
    await $('#strength').fill('0.6');
    await check();
    await inspect();
    await page.route('**/api/studio/sdxl-canny',async r=>{
      const response=await r.fetch();
      const body=await response.json();
      body.record.tensor_sha256='a'.repeat(64);
      await r.fulfill({response,json:body});
    },{times:1});
    await pair();
    assert(await $('#image').isHidden());
    assert.equal(await $('#controlDigest').textContent(),'');
    await $('#reload').click();
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    await check();
    await inspect();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await $('#strength').fill('0.55');
    assert(await $('#cpuPanel').isHidden());
    assert.equal(await $('#cpuDigest').textContent(),'');
    await $('#strength').fill('0.6');
    await check();
    await page.route('**/api/studio/sdxl-inputs',async r=>{
      const response=await r.fetch();
      const body=await response.json();
      body.record.tensor_sha256='e'.repeat(64);
      await r.fulfill({response,json:body});
    },{times:1});
    await inspect();
    assert(await $('#image').isHidden());
    assert.equal(await $('#cpuDigest').textContent(),'');
    await $('#reload').click();
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    await check();
    assert.equal(await $('#planDigest').textContent(),first);
    const saved=await $('#savedPlan').inputValue();
    assert(saved.startsWith('AFD1|') && saved.endsWith('|'+first));
    assert.equal(saved.split('|').length,8);
    assert.equal(saved.split('|')[4],'-');
    assert.equal(saved.split('|')[5],'-');
    const recover=async text=>{
      await $('#priorPlan').fill(text);
      await $('#restorePlan').click();
      await page.waitForFunction(()=>!document.getElementById('reload').disabled);
    };
    const explicit=async()=>{
      await $('#strength').fill('0.72');
      await $('#steps').fill('20');
      await field.fill('0');
      await check();
      return $('#savedPlan').inputValue();
    };
    const edited=await explicit();
    assert.notEqual(edited,saved);
    assert.equal(edited.split('|')[5],'0');
    for(const bad of [saved.slice(1),saved+'|more',saved.replace('|0.6|','|Infinity|'),
        saved.replace('|0.6|','|0x1|'),saved.replace('|-|-|','|20.5|-|'),saved.replace('|-|-|','|-|21|'),
        saved.replace('|42|','|43|'),saved.replace('|0.6|','|0.61|'),saved.replace('|-|-|','|20|-|'),
        saved.slice(0,-1)+(saved.endsWith('a')?'b':'a')]) {
      await recover(bad);
      assert.equal(await $('#savedPlan').inputValue(),'');
      assert(await $('#planResult').isHidden());
      assert.equal(await $('#strength').inputValue(),'0.72');
      assert.equal(await field.inputValue(),'0');
      assert.equal(await $('#steps').inputValue(),'20');
      assert((await $('#planStatus').textContent()).includes('未恢复'));
    }
    await recover(saved);
    assert.equal(await $('#steps').inputValue(),'');
    assert.equal(await field.inputValue(),'');
    assert.equal(await $('#savedPlan').inputValue(),saved);
    assert.equal(await $('#priorPlan').inputValue(),'');
    assert((await $('#planStatus').textContent()).includes('已恢复'));
    await page.reload();
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    assert.equal(await $('#savedPlan').inputValue(),'');
    await recover(edited);
    assert.equal(await $('#savedPlan').inputValue(),edited);
    assert.equal(await $('#strength').inputValue(),'0.72');
    assert.equal(await field.inputValue(),'0');
    await recover(saved);
    assert.equal(await $('#planDigest').textContent(),first);
    await $('#steps').fill('20');
    assert.equal(await $('#planDigest').textContent(),'');
    await field.fill('0');
    await check();
    assert(!(await $('#planSettings').textContent()).includes('默认'));
    assert((await $('#planSettings').textContent()).includes('引导系数 0'));
    assert.notEqual(await $('#planDigest').textContent(),first);
    await $('#strength').fill('0.01');
    await check();
    assert((await $('#planStatus').textContent()).includes('不足'));
    assert(await $('#planResult').isHidden());
    await $('#seed').fill('15');
    assert(await $('#checkPlan').isDisabled());
    assert((await $('#planStatus').textContent()).includes('先保存取舍'));
    assert((await $('#planStatus').textContent()).includes('42'));
    await $('#seed').fill('42');
    assert(await $('#checkPlan').isEnabled());
    await $('#source').selectOption('2');
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    assert.equal(await $('#steps').inputValue(),'');
    await recover(saved);
    assert((await $('#planStatus').textContent()).includes('未恢复'));
    await check();
    assert((await $('#planStatus').textContent()).includes('超过'));
    assert(await $('#planResult').isHidden());
    await $('#source').selectOption('0');
    await $('#image').waitFor();
    await $('#planPanel summary').click();
    await check();
    assert.equal(await $('#planDigest').textContent(),first);
    await page.route('**/api/studio/sdxl-draft',async r=>{
      const response=await r.fetch();
      const body=await response.json();
      body.settings[1].value=21;
      await r.fulfill({response,json:body});
    },{times:1});
    await check();
    assert(await $('#image').isHidden());
    assert.equal(await $('#planDigest').textContent(),'');
    await $('#reload').click();
    await $('#image').waitFor();
    assert(await $('#submit').isDisabled()&&!await $('#confirm').isChecked());
    // 只有收到明确的停用标记才锁定两个重算入口，普通 503 仍可重新核对。
    for(const target of ['storage','sdxl-inputs','sdxl-canny','busy-inputs','busy-canny','busy-draft','sdxl-draft']) {
      await page.reload();
      await $('#image').waitFor();
      await $('#planPanel summary').click();
      const busy=target.startsWith('busy-');
      const url=target==='storage'?'sdxl-inputs':target.replace('busy-','sdxl-');
      if(url!=='sdxl-draft') await check();
      if(url==='sdxl-canny') {
        await inspect();
        await $('#edgePanel > summary').click();
        await edges();
      }
      const stopped=!busy && target!=='storage';
      let count=0;
      await page.route('**/api/studio/'+url,r=>{
        count++;
        return r.fulfill({status:503,body:'',headers:busy?{'X-Preprocess':'busy'}:stopped?{'X-Preprocess':'stopped'}:{}});
      },{times:1});
      if(url==='sdxl-canny') await pair();
      else if(url==='sdxl-draft') {
        await $('#checkPlan').click();
        await page.waitForFunction(()=>!document.getElementById('reload').disabled);
      }
      else await inspect();
      assert.equal(count,1);
      assert((await $('#note').textContent()).includes('本机核对正忙')===busy);
      assert((await $('#note').textContent()).includes('预处理进程异常')===stopped);
      assert(await $('#image').isHidden());
      assert.equal(await $('#cpuDigest').textContent(),'');
      assert.equal(await $('#controlDigest').textContent(),'');
      await $('#reload').click();
      await $('#image').waitFor();
      await $('#planPanel summary').click();
      assert.equal(await $('#checkPlan').isDisabled(),stopped);
      assert.equal(await $('#measureLengths').isDisabled(),stopped);
      assert.equal(await $('#restorePlan').isDisabled(),stopped);
      if(!stopped) await check();
      assert.equal(await $('#checkInputs').isDisabled(),stopped);
      assert(await $('#checkControl').isDisabled());
      assert.equal(count,1);
    }
    for(const [target,state] of [['sdxl-draft','busy'],['sdxl-inputs','stopped'],['sdxl-canny','busy']]) {
      await page.reload();
      await $('#image').waitFor();
      await $('#planPanel summary').click();
      if(target!=='sdxl-draft') await check();
      if(target==='sdxl-canny') {
        await inspect();
        await $('#edgePanel > summary').click();
        await edges();
      }
      let count=0;
      await page.route('**/api/studio/'+target,r=>{
        count++;
        return r.fulfill({status:503,body:'',headers:{'X-Tokenizer':state}});
      },{times:1});
      if(target==='sdxl-draft') await $('#checkPlan').click();
      else if(target==='sdxl-canny') await pair();
      else await inspect();
      const stopped=state==='stopped';
      await page.waitForFunction(text=>document.getElementById('note').textContent.includes(text),
                                 stopped?'分词进程异常':'分词器正忙');
      assert.equal(await $('#cpuDigest').textContent(),'');
      assert.equal(await $('#controlDigest').textContent(),'');
      assert(await $('#image').isHidden());
      await $('#reload').click();
      await $('#image').waitFor();
      assert.equal(await $('#checkPlan').isDisabled(),stopped);
      assert.equal(await $('#measureLengths').isDisabled(),stopped);
      assert.equal(await $('#restorePlan').isDisabled(),stopped);
      assert.equal(count,1);
    }
    assert.deepEqual(errors,[]);
    console.log('PASS',host,width,'tokenizer feedback, 3 busy responses, 3 stops, worker stop, storage distinction, restore, wrong source, tampering, defaults, overrides, too few steps, overflow, seed, CPU inputs, Canny pairing, reload and compare receipts, mixed response, recovery');
    await page.close();
  }
}finally{await browser.close()}
