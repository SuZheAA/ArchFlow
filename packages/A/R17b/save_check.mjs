import {createRequire} from 'node:module';
import {resolve} from 'node:path';
import assert from 'node:assert/strict';

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || 'engineering/ci','package.json'))('@playwright/test');
const origin='http://127.0.0.1:'+process.argv[2];
const kind=process.env.ARCHFLOW_SAVE_CASE;
const browser=await chromium.launch({channel:'msedge',args:['--disable-gpu']});
try {
  const page=await browser.newPage({viewport:{width:kind==='local'?390:1280,height:880},serviceWorkers:'block'});
  const $=id=>page.locator('#'+id);
  page.setDefaultTimeout(15000);
  const errors=[],posts=[];
  page.on('pageerror',e=>errors.push(e.name));
  await page.route('**/*',r=>{
    const req=r.request();
    if(req.method()==='GET' && (req.url().startsWith(origin+'/') || req.url().startsWith('blob:')))
      return r.continue();
    if(req.method()==='POST' && ['submit','save','save-receipt'].some(k=>req.url()===origin+'/api/studio/'+k)) {
      posts.push(req.url().split('/').pop());
      return r.continue();
    }
    errors.push('unexpected request');
    return r.abort();
  });
  async function prepare(seed,index) {
    await $('image').waitFor();
    await $('seed').fill(String(seed));
    await $('confirm').check();
    await $('submit').click();
    await $('revision').waitFor();
    await $('parent').selectOption({index});
    await $('decision').selectOption('revise');
    await $('reason').fill('调整入口');
    await $('comment').fill('只在合成库内核对');
    await $('approve').check();
  }
  async function verifyBlocked(start) {
    await $('revision').waitFor({state:'hidden'});
    assert.deepEqual(posts.slice(start),[]);
    assert.match(await $('note').textContent(),/尚未发送保存请求/);
    assert(await $('lookupSave').isHidden() && await $('image').isHidden());
    assert(await $('submit').isDisabled() && await $('save').isDisabled());
    assert.equal(await $('reopen').getAttribute('href'),null);
    assert.equal(await $('open').getAttribute('href'),null);
    assert.equal(await $('receipt').textContent(),'');
    assert.equal(await $('approve').isChecked(),false);
  }
  await page.goto(origin+'/studio#'+process.env.PREVIEW_TOKEN);
  if(kind==='historical') {
    await page.evaluate(()=>{
      const real=window.fetch.bind(window);
      window.fetch=async(path,opts)=>{
        const response=await real(path,opts);
        const mode=window.mode;
        if(!mode || !response.ok) return response;
        const task=/^\/api\/\d+$/.test(path);
        const source=path.startsWith('/api/studio/source?');
        if(!task && !source) return response;
        if(mode==='stop' && task) {
          const parse=response.json.bind(response);
          response.json=async()=>{
            const row=await parse();
            await new Promise(resolve=>{window.release=resolve;});
            return row;
          };
          return response;
        }
        const headers=new Headers(response.headers);
        const data=await response.json();
        if(task && mode==='attempt') data.effective++;
        if(task && mode==='changed-width') data.output.width++;
        if(task && mode==='changed-height') data.output.height++;
        if(task && mode==='invalid-late') data.attempts[0].late='0';
        if(task && mode==='changed-output') data.output_sha256=(data.output_sha256[0]==='0'?'1':'0')+data.output_sha256.slice(1);
        if(task && mode==='missing-output') data.output=null;
        if(task && mode==='host') data.host=data.host==='rhino'?'sketchup':'rhino';
        if(task && mode==='projection') delete data.projection;
        if(task && mode==='original') data.original_sha256='0'.repeat(64);
        if(source && mode==='expiry') headers.set('X-Source-Expires-Ms','1');
        if(source && mode==='parent') data.parents=[];
        return new Response(JSON.stringify(data),{headers});
      };
    });
    for(const mode of ['attempt','changed-output','changed-width','changed-height','invalid-late','missing-output','original','host','projection','expiry','parent','stop']) {
      await prepare(10,1);
      await page.evaluate(mode=>{window.mode=mode;},mode);
      const before=posts.length;
      await $('save').click();
      if(mode==='stop') {
        await page.waitForFunction(()=>!!window.release);
        await $('stopSave').click();
      }
      await verifyBlocked(before);
      await page.evaluate(()=>{window.mode=null;});
      await $('reload').click();
      await $('image').waitFor();
      if(mode==='stop') {
        await page.evaluate(async()=>{
          window.release();
          await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
        });
        assert(await $('image').isVisible() && await $('revision').isHidden());
        assert.deepEqual(posts.slice(before),[]);
      }
      console.log('PASS',mode,'no save before verification');
    }
  }
  const localParent=['local','local-view','local-result'].includes(kind);
  if(localParent) {
    await prepare(9,0);
    await $('save').click();
    await $('reopen').waitFor();
    assert.deepEqual(posts,['submit','save','save-receipt']);
  }
  if(kind==='local-view'||kind==='local-result') {
    await page.evaluate(kind=>{
      const real=window.fetch.bind(window);
      window.fetch=async(path,opts)=>{
        const response=await real(path,opts);
        if(!/^\/api\/\d+$/.test(path) || !response.ok) return response;
        const data=await response.json();
        if(data.version) {
          if(kind==='local-view') data.brief_version++;
          else data.output_sha256=(data.output_sha256[0]==='0'?'1':'0')+data.output_sha256.slice(1);
        }
        return Response.json(data,{headers:response.headers});
      };
    },kind);
  }
  const choice=localParent?2:kind==='historical'?1:0;
  await prepare(10,choice);
  const start=posts.length;
  const answer=await page.request.get(origin+'/api/studio/sources',{
    headers:{'X-Preview':process.env.PREVIEW_TOKEN,'X-Fixture':kind},maxRedirects:0
  });
  assert.equal(answer.status(),200);
  await $('save').click();
  await verifyBlocked(start);
  assert.deepEqual(errors,[]);
  console.log('PASS',kind,'before save, no decision or receipt request');
} finally {await browser.close();}
