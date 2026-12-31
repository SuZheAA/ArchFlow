import assert from "node:assert/strict";
import {createRequire} from "node:module";
import {resolve} from "node:path";
import {readFileSync} from "node:fs";

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI, "package.json"))("@playwright/test");
const token=readFileSync(0,"utf8").trim();
if(!/^[A-Za-z0-9_-]{43}$/.test(token)) throw Error("需要本轮测试令牌");
const origin="http://127.0.0.1:8789", host=process.argv[2];
const browser=await chromium.launch({channel:"msedge",args:["--disable-gpu"]});
try {
  for (const width of [1280,390]) {
    const context=await browser.newContext({viewport:{width,height:850}});
    const errors=[];
    context.on("page",p=>p.on("pageerror",e=>errors.push(e.name)));
    context.setDefaultTimeout(16000);
    await context.route("**/*",r=>{
      const req=r.request(), url=req.url();
      if(url.includes(token) || (req.postData()||"").includes(token) ||
         (!url.startsWith(origin+"/") && !url.startsWith("blob:"))) {
        errors.push("unexpected request");
        return r.abort();
      }
      if(url.includes("/api/projects") && req.headers()["x-preview"]) errors.push("mixed headers");
      return r.continue();
    });
    const p=await context.newPage();
    await p.goto(origin+"/projects/");
    await p.locator("aside.studio").waitFor();
    assert(await p.locator("aside.studio button").isHidden());
    await p.goto(origin+"/projects/#"+token);
    const open=p.locator("aside.studio button");
    await open.waitFor();
    // 有效请求的结果在地址失效后才到达，不能重新显示旧入口。
    await p.evaluate(()=>{
      const original=Response.prototype.json;
      Response.prototype.json=async function(){
        const result=await original.call(this);
        if(this.url.endsWith("/api/studio/sources")){
          Response.prototype.json=original;
          return new Promise(resolve=>{window.releaseSources=()=>resolve(result)});
        }
        return result;
      };
    });
    await p.goto(origin+"/projects/#empty");
    await open.waitFor({state:"detached"});
    await p.goto(origin+"/projects/#"+token);
    await p.waitForFunction(()=>!!window.releaseSources);
    await p.goto(origin+"/projects/#invalid");
    await p.waitForFunction(()=>location.hash==="#invalid");
    await p.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>{
      window.releaseSources();
      requestAnimationFrame(()=>resolve());
    })));
    assert(await open.isHidden());
    await open.waitFor({state:"detached"});
    await p.goto(origin+"/projects/#"+token);
    await open.waitFor();
    const parent=process.env.STUDIO_PARENT;
    const project=(parent?"继续 ":"住宅 ")+width;
    await p.getByLabel("新项目名称").fill(project);
    await p.getByRole("button",{name:/新建项目/}).click();
    await p.locator("article h2").getByText(project).waitFor();
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const [page]=await Promise.all([context.waitForEvent("page"),open.click()]);
    assert(await page.evaluate(()=>window.opener===null));
    const $=s=>page.locator(s);
    for(const i of [0,1]){
      await $("#image").waitFor();
      if(i) await $("#source").selectOption("1");
      const label=host+" · "+(i?"平行":"透视");
      await page.waitForFunction(l=>document.getElementById("host").textContent===l,label);
      assert(await $("#submit").isDisabled());
      await $("#seed").fill(String(width+i+(parent?10:0)));
      await $("#confirm").check();
      await $("#submit").click();
      await $("#revision").waitFor();
      assert.equal(await $("#parent option").count(),parent && !i ? 2 : 1);
      assert.equal(await $("#parent").inputValue(),"");
      if(parent && !i){
        await $("#parent").selectOption(parent);
        assert.equal(await $("#parentId").textContent(),"父版号 "+parent);
      }
      await $("#decision").selectOption("keep");
      await $("#reason").fill("演示记录");
      await $("#comment").fill("离线流程复测");
      await $("#approve").check();
      await $("#save").click();
      await $("#reopen").waitFor();
      const [view]=await Promise.all([context.waitForEvent("page"),$("#reopen").click()]);
      await view.locator("#output img").waitFor();
      assert(await view.locator("#original img").isVisible());
      assert(await view.locator("#retry").isHidden());
      assert.equal(await view.locator("#version").textContent(),(await $("#receipt").textContent()).slice(-64));
      await view.close();
    }
    assert.equal(await p.locator("article h2").textContent(),project);
    assert.deepEqual(errors,[]);
    await context.close();
    console.log("PASS",host,width,parent?"resume":"initial","two views, version save and read-only reopen, separate project and no external requests");
  }
} finally {await browser.close();}
