import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';
const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const kind=process.env.ARCHFLOW_RECEIPT_CASE;
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
const errors=[];
async function create(lookup){
  const page=await browser.newPage({viewport:{width:lookup?390:1280,height:860},serviceWorkers:'block'});
  const $=id=>page.locator('#'+id);
  page.setDefaultTimeout(16000);
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',r=>{
    const req=r.request();
    if(req.method()==='GET' && (req.url().startsWith(origin+'/')||req.url().startsWith('blob:')))
      return r.continue();
    if(req.method()==='POST' && ['save','save-receipt','submit'].some(name=>req.url()===origin+'/api/studio/'+name))
      return r.continue();
    errors.push('unexpected request');
    return r.abort();
  });
  if(lookup) await page.clock.install();
  await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
  await $('image').waitFor();
  await $('seed').fill(lookup?'10':'9');
  await $('confirm').check();
  await $('submit').click();
  await $('revision').waitFor();
  await $('parent').selectOption({index:1});
  await $('decision').selectOption('revise');
  await $('reason').fill('测试退台');
  await $('comment').fill('模拟取舍');
  await $('approve').check();
  const project=(await $('recordCode').inputValue()).split('|')[1];
  await page.evaluate(lookup=>{
    const original=window.fetch;
    window.lookups=0;
    window.saves=0;
    window.fetch=async(url,opts)=>{
      const result=await original(url,opts);
      const save=url.endsWith('/save');
      const receipt=url.endsWith('/save-receipt');
      if(!save && !receipt) return result;
      if(save) window.saves++;
      if(receipt){
        const body=JSON.parse(opts.body);
        if(Object.keys(body).join()!=='operation' || body.operation!==window.row.operation)
          throw Error('unexpected lookup');
        window.lookups++;
        // 清空表单后，错误项目在第一次查回执时即被拒绝。
        if(window.mismatch && result.ok){
          const data=await result.json();
          const other=data.project==='prj_'+'a'.repeat(24)?'prj_'+'b'.repeat(24):'prj_'+'a'.repeat(24);
          return new Response(JSON.stringify({...data,project:other}),{headers:result.headers});
        }
        if(!lookup || window.release) return result;
        // 已成功写入，只扣住首次查询的正文。到期后只能重新查回执。
        if(window.lookups===1 && result.ok){
          const headers=new Headers(result.headers);
          headers.set('X-Receipt-Expires-Ms',String(Date.now()+12000));
          const data=await result.json();
          const late=new Response(null,{headers});
          late.json=()=>new Promise(resolve=>{
            window.releaseFirst=()=>resolve(data);
            window.firstSignal=opts.signal;
          });
          return late;
        }
      }
      if(!result.ok) return result;
      const json=result.json.bind(result);
      result.json=async()=>{
        const value=await json();
        if(save) window.row=value;
        if(save && lookup) throw Error('lost response');
        await new Promise(resolve=>{window.release=resolve;});
        return value;
      };
      return result;
    };
  },lookup);
  await $('save').click();
  if(lookup){
    await $('lookupSave').waitFor();
    await $('lookupSave').click();
    await page.waitForFunction(()=>!!window.releaseFirst);
    await page.clock.fastForward(13000);
    assert(await page.evaluate(()=>window.firstSignal.aborted),'first lookup still waiting');
    assert(await $('stopLookup').isHidden() && await $('foundSave').isHidden());
    assert.match(await $('note').textContent(),/显示授权已到期.*仍无法确认保存结果.*勿重复提交/);
    assert(await $('lookupSave').isVisible());
    assert.equal(await page.evaluate(()=>window.saves),1);
    if(project){
      assert.equal(await page.evaluate(()=>window.row.project),project);
      await page.evaluate(()=>{window.mismatch=true;});
      await $('lookupSave').click();
      await $('stopLookup').waitFor({state:'hidden'});
      assert(await $('lookupSave').isVisible() && await $('revision').isHidden());
      assert.equal(await $('foundSave').getAttribute('href'),null);
      assert.equal(await $('reopen').getAttribute('href'),null);
      assert.equal(await page.evaluate(()=>window.lookups),2);
      await page.evaluate(()=>{window.mismatch=false;});
      console.log('PASS',kind,'different project rejected, original lookup retained');
    }
    await $('lookupSave').click();
  }
  await page.waitForFunction(()=>!!window.release);
  const row=await page.evaluate(()=>window.row);
  assert.match(row.version,/^[a-f0-9]{64}$/);
  const status=async()=>{
    const answer=await page.request.post(origin+'/api/studio/save-receipt',{
      headers:{Origin:origin,'X-Preview':process.env.PREVIEW_TOKEN},maxRedirects:0,data:{operation:row.operation}
    });
    return answer.status();
  };
  assert.equal(await status(),200);
  return {page,$,row,status,lookup,project};
}
try {
  const both=[await create(false),await create(true)];
  assert.notEqual(both[0].row.version,both[1].row.version);
  const change=await both[0].page.request.get(origin+'/api/studio/sources',{
    headers:{'X-Preview':process.env.PREVIEW_TOKEN,'X-Fixture':kind},maxRedirects:0
  });
  assert.equal(change.status(),200);
  for(const {page,$,row,status,lookup,project} of both){
    const code=await status();
    if(kind!=='archive') assert.equal(code,409);
    const mode=lookup?'lookup':'save';
    await page.evaluate(()=>window.release());
    if(kind==='archive'){
      assert.equal(code,200);
      await $('foundSave').waitFor();
      assert.match(await $('note').textContent(),/已归档/);
      assert((await $('note').textContent()).endsWith(row.version));
      const state=await page.request.get(origin+'/api/'+row.slot,{
        headers:{'X-Preview':process.env.PREVIEW_TOKEN},maxRedirects:0
      });
      assert.equal(state.status(),200);
      const data=await state.json();
      assert(data.archived && !data.retryable && data.version===row.version);
    }else{
      await $('lookupSave').waitFor();
      assert.equal(await $('foundSave').getAttribute('href'),null);
      assert(!(await $('note').textContent()).includes(row.version));
      assert.equal(await $('receipt').textContent(),'');
    }
    assert(await $('revision').isHidden() && await $('image').isHidden());
    assert(await $('confirm').isDisabled() && await $('submit').isDisabled());
    assert.equal(await $('reopen').getAttribute('href'),null);
    if(lookup){
      const before=await $('note').textContent();
      const link=await $('foundSave').getAttribute('href');
      await page.evaluate(async()=>{
        window.releaseFirst();
        await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
      });
      assert.equal(await $('note').textContent(),before);
      assert.equal(await $('foundSave').getAttribute('href'),link);
      console.log('PASS',kind,'expired first lookup, late reply ignored');
    }
    assert.equal(await page.evaluate(()=>window.saves),1);
    assert.equal(await page.evaluate(()=>window.lookups),lookup?(project?4:3):1);
    console.log('PASS',kind,mode,code,kind==='archive'?'read only':'blocked');
    await page.close();
  }
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
