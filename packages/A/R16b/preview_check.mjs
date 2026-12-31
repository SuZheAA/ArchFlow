// 仅供独立空库，使用本地生成的 120×80 测试图。
import {createRequire} from "node:module";
import {resolve} from "node:path";
import {readFileSync} from "node:fs";
import assert from "node:assert/strict";

const [phase,runtime,out] = process.argv.slice(2);
const {chromium} = createRequire(resolve(runtime,"engineering/ci/package.json"))("@playwright/test");
const root = "http://127.0.0.1:8789";
const browser = await chromium.launch({channel:"msedge",args:["--disable-gpu"]});
const page = await browser.newPage({serviceWorkers:"block"});
const errors = [];
page.on("pageerror",e=>errors.push(e.message));
page.setDefaultTimeout(6000);
const api = root+"/api/projects";
const post = async (url,data,headers={})=>{
  const res = await page.request.post(url,{data,headers,maxRedirects:0});
  assert(res.ok(),String(res.status()));
  return res.json();
};
const seed = async (name,headers={})=>{
  const {project_id} = await post(api,{name});
  const path = api+"/"+project_id+"/assets";
  const {asset_id} = await post(path,readFileSync(resolve(out,"test.png")),{
    "x-filename":"test.png","x-source":"synthetic","x-rights-ref":"fixture","x-local-use":"allowed",...headers
  });
  return ()=>post(path+"/"+asset_id+"/revoke",{});
};
const open = async name=>{
  await page.locator(".list .item",{hasText:name}).first().click();
  await page.locator("article h2",{hasText:name}).waitFor();
};
const thumb = page.locator(".thumb img:visible");
const button = page.locator(".thumb:enabled");
const full = page.locator(".full:visible");
const download = page.locator(".desk a[download]");
try {
  await page.route("**/*",r=>new URL(r.request().url()).origin===root?r.continue():r.abort());
  assert.equal(phase,"after");
  const list = await page.request.get(api,{maxRedirects:0});
  assert(list.ok() && (await list.json()).length===0,"请使用独立空库");
  await page.addInitScript(()=>{
    const decode = HTMLImageElement.prototype.decode;
    const now = Date.now;
    window.offset = 0;
    Date.now = ()=>now()+window.offset;
    window.images = new Set();
    const create = URL.createObjectURL, release = URL.revokeObjectURL;
    URL.createObjectURL = blob=>{
      const url = create(blob);
      window.images.add(url);
      return url;
    };
    URL.revokeObjectURL = url=>{window.images.delete(url);release(url);};
    HTMLImageElement.prototype.decode = async function(){
      await decode.call(this);
      const kind = this.closest(".thumb")?"thumb":"full";
      if (window.hold===kind) {
        window.hold = "";
        await new Promise(resolve=>{window.resumeImage=resolve;});
      }
    };
  });
  const denied = async ()=>{
    await page.locator(".thumb:disabled",{hasText:"授权不可用"}).waitFor();
    assert.equal(await page.locator(".thumb img,.full,.desk a[download]").count(),0);
    assert.equal(await page.evaluate(()=>window.images.size),0);
  };
  const hold = async kind=>page.evaluate(k=>{window.hold=k;},kind);
  const waiting = async ()=>{
    await page.waitForFunction(()=>!!window.resumeImage);
    assert.equal(await full.count()+await download.count(),0);
  };
  const resume = async ()=>page.evaluate(async ()=>{
    window.resumeImage();
    await new Promise(requestAnimationFrame);
  });
  const advance = async ms=>page.evaluate(delta=>{
    window.offset+=delta;
    document.dispatchEvent(new Event("visibilitychange"));
  },ms);
  const revokeOld = await seed("登记不可读");
  await page.goto(root);
  await open("登记不可读");
  await thumb.waitFor();
  await button.click();
  await full.waitFor();
  await download.waitFor();
  await revokeOld();
  let release;
  const held = new Promise(done=>{release=done;});
  await page.route("**/work",async r=>{
    await held;
    await r.fulfill({status:503,json:{detail:"DATABASE_BUSY"}});
  },{times:1});
  const refresh = page.getByRole("button",{name:"刷新工作台"});
  const cleared = async ()=>{
    assert.equal(await page.locator(".thumb img,.full,.desk a[download]").count(),0);
    assert.equal(await page.evaluate(()=>window.images.size),0);
  };
  try {
    await Promise.all([page.waitForRequest("**/work"),refresh.click()]);
    await cleared();
  } finally {release();}
  await page.getByText(/项目库正被占用/).waitFor();
  await cleared();
  await refresh.click();
  await page.getByText("已撤权").waitFor();
  await cleared();
  console.log("PASS pending and failed refresh hides stale images, retry sees revocation");

  await seed("超时恢复");
  await page.goto(root);
  await open("超时恢复");
  await thumb.waitFor();
  await button.click();
  await full.waitFor();
  await page.evaluate(()=>{
    const timeout = AbortSignal.timeout;
    AbortSignal.timeout = ms=>{
      if (ms!==30000) return timeout(ms);
      window.deadline = new AbortController();
      return window.deadline.signal;
    };
  });
  for (const part of ["work","presets"]) {
    let resumeRequest;
    const pending = new Promise(done=>{resumeRequest=done;});
    await page.route("**/"+part,async r=>{
      await pending;
      await r.abort();
    },{times:1});
    try {
      await page.evaluate(()=>{window.deadline=null;});
      await Promise.all([page.waitForRequest("**/"+part),refresh.click()]);
      if (part==="work") await cleared();
      const armed = await page.evaluate(()=>{
        if (!window.deadline) return false;
        window.deadline.abort(new DOMException("timeout","TimeoutError"));
        return true;
      });
      assert(armed,"missing refresh deadline");
      await page.getByText("工作台刷新超时，请重新刷新核对。").waitFor();
      assert.equal(await page.locator(".desk fieldset").isDisabled(),false);
      if (part==="work") await cleared();
    } finally {resumeRequest();}
    await refresh.click();
    await thumb.waitFor();
    await button.click();
    await full.waitFor();
    await download.waitFor();
    console.log("PASS refresh timeout and retry",part);
  }


  for (const kind of ["thumb","full"]) {
    const revoke = await seed(kind);
    await page.goto(root);
    let revoked = false;
    await page.route("**/preview/"+kind,async r=>{
      const response = await r.fetch({maxRedirects:0});
      assert(response.ok());
      await revoke();
      revoked = true;
      await r.fulfill({response});
    },{times:1});
    await open(kind);
    if (kind==="full") {await thumb.waitFor();await button.click();}
    await denied();
    assert(revoked);
    console.log("PASS revoke before delivery",kind);
  }
  for (const kind of ["thumb","full"]) {
    const name = "decode-"+kind;
    const revoke = await seed(name);
    await page.goto(root);
    await hold(kind);
    await open(name);
    if (kind==="full") {await thumb.waitFor();await button.click();}
    await waiting();
    if (kind==="thumb") assert.equal(await thumb.count(),0);
    await revoke();
    await resume();
    await denied();
    console.log("PASS revoke during decode",kind);
  }
  const timed = {"x-expires-at":new Date(Date.now()+120000).toISOString()};
  await seed("到期",timed);
  await seed("切换");
  await page.goto(root);
  await open("到期");
  await thumb.waitFor();
  await button.click();
  await full.waitFor();
  await download.waitFor();
  await advance(121000);
  await denied();
  console.log("PASS expiry after presentation");

  await page.goto(root);
  await hold("thumb");
  await open("到期");
  await waiting();
  await advance(121000);
  await resume();
  await denied();
  console.log("PASS expiry during decode");

  await page.goto(root);
  await hold("full");
  await open("切换");
  await thumb.waitFor();
  await button.click();
  await waiting();
  await advance(31000);
  await page.getByText("预览读取超时，请重新读取。").waitFor();
  await resume();
  assert.equal(await full.count()+await download.count(),0);
  assert.equal(await page.evaluate(()=>window.images.size),1);
  await page.getByRole("button",{name:"重新读取"}).click();
  await full.waitFor();
  await download.waitFor();
  console.log("PASS decode timeout, late completion, retry");

  await page.goto(root);
  await hold("full");
  await open("切换");
  await thumb.waitFor();
  await button.click();
  await waiting();
  await open("到期");
  await thumb.waitFor();
  await resume();
  assert.equal(await full.count()+await download.count(),0);
  assert.equal(await page.evaluate(()=>window.images.size),1);
  console.log("PASS switch project during decode");

  await page.goto(root);
  await page.route("**/preview/thumb",async r=>{
    const response = await r.fetch({maxRedirects:0});
    await r.fulfill({response,headers:{...response.headers(),"x-original-id":"wrong"}});
  },{times:1});
  await open("切换");
  await page.getByText("缩略图不可用，请刷新").waitFor();
  assert.equal(await thumb.count(),0);
  await page.getByRole("button",{name:"刷新工作台"}).click();
  await thumb.waitFor();
  await page.route("**/assets",async r=>{
    const response = await r.fetch({maxRedirects:0});
    const records = await response.json();
    records[0].project_id = "other";
    await r.fulfill({response,json:records});
  },{times:1});
  await button.click();
  await denied();
  console.log("PASS thumbnail identity, refresh, cross-project record");

  await page.goto(root);
  await open("切换");
  await thumb.waitFor();
  await button.click();
  await full.waitFor();
  await page.evaluate(()=>window.dispatchEvent(new Event("pagehide")));
  assert.equal(await page.locator(".thumb img,.full,.desk a[download]").count(),0);
  assert.equal(await page.evaluate(()=>window.images.size),0);
  console.log("PASS pagehide cleanup");
  const revoke = await seed("刷新撤权");
  await page.goto(root);
  await open("刷新撤权");
  await thumb.waitFor();
  await button.click();
  await full.waitFor();
  await revoke();
  await page.route("**/presets",r=>r.fulfill({status:503,json:{detail:"DATABASE_BUSY"}}),{times:1});
  await page.getByRole("button",{name:"刷新工作台"}).click();
  await page.getByText("已撤权").waitFor();
  await page.getByText(/项目库正被占用/).waitFor();
  assert.equal(await page.locator(".thumb img,.full,.desk a[download]").count(),0);
  assert.equal(await page.evaluate(()=>window.images.size),0);
  console.log("PASS refresh revocation despite subsequent preset failure");
  assert.deepEqual(errors,[]);
} finally {await browser.close();}
