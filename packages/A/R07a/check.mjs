// 只接收本包刚生成的离线 HTML。观察与下载均为测试数据。
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {tmpdir} from "node:os";
import {readFile,writeFile,mkdtemp,unlink,rmdir} from "node:fs/promises";
import {createRequire} from "node:module";
import {resolve} from "node:path";
import {pathToFileURL} from "node:url";

const {chromium}=createRequire(resolve(process.env.ARCHFLOW_CI || "engineering/ci","package.json"))("@playwright/test");
const url=pathToFileURL(resolve(process.argv[2])).href;
const original=await readFile(new URL(url),"utf8");
const browser=await chromium.launch({channel:"msedge",args:["--disable-gpu"]});
const errors=[];
try {
  const page=await browser.newPage({viewport:{width:1350,height:946},serviceWorkers:"block"});
  page.on("pageerror",error=>errors.push(error.message));
  page.setDefaultTimeout(6000);
  let permitted=url;
  await page.route("**/*",route=>{
    if(route.request().url()===permitted) return route.continue();
    errors.push("意外请求");
    return route.abort();
  });
  const $=id=>page.locator("#"+id);
  const ready=async()=>{
    await page.waitForFunction(()=>!document.getElementById("inputs").disabled);
    assert.equal(await page.locator("[data-save=summary]").isDisabled(),false);
  };
  async function choose(id,key) {
    await $(id).selectOption(key);
    await ready();
    assert.equal(await $(id).inputValue(),key);
  }
  async function save(selector) {
    const [file]=await Promise.all([page.waitForEvent("download"),page.locator(selector).click()]);
    const chunks=[];
    for await(const chunk of await file.createReadStream()) chunks.push(chunk);
    return Buffer.concat(chunks);
  }
  async function restore(value,pattern) {
    const buffer=Buffer.isBuffer(value)?value:Buffer.from(JSON.stringify(value));
    await $("restore").setInputFiles({name:"review.json",mimeType:"application/json",buffer});
    await ready();
    assert.match(await $("notice").textContent(),pattern);
  }
  const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
  await page.goto(url);
  await ready();
  assert.match(await $("notice").textContent(),/已核对/);
  assert.ok(await fits());
  for(const mode of ["mask","candidate","changes","compare"]) {
    await page.locator("[data-mode="+mode+"]").click();
    assert.equal(await $("move").isVisible(),mode==="compare");
  }
  await $("move").press("End");
  assert.equal(await $("move").inputValue(),"100");
  await $("zoom").click();
  await $("frame").click({position:{x:16,y:16}});
  assert.match(await $("position").textContent(),/选区外/);
  const proofs=new Set();
  for(const view of ["RH-P","RH-O","SU-P","SU-O"]) {
    await choose("view",view);
    for(const face of ["front","roof"]) {
      await choose("face",face);
      for(const finish of ["brick","oak","fault"]) {
        await choose("finish",finish);
        const fault=finish==="fault";
        assert.equal(await $("outside").textContent(),fault?"152":"0");
        assert.equal(await $("items").locator("button").count(),fault?3:0);
        assert.equal(await $("entry").isVisible(),fault);
        proofs.add((await $("trace").textContent()).split("绑定 ")[1]);
      }
    }
  }
  assert.equal(proofs.size,24);
  await page.setViewportSize({width:390,height:840});
  assert.ok(await fits());
  const row=JSON.parse(await save("[data-save=summary]"));
  assert.ok(proofs.has(row.id));
  assert.deepEqual(row.summary.regions.map(r=>r.pixels),[91,60,1]);
  for(const key of ["parent","mask","changes","candidate"]) {
    const png=await save("[data-save="+key+"]");
    assert.equal(png.readUInt32BE(16),1024);
    assert.equal(png.readUInt32BE(20),1024);
    assert.equal(createHash("sha256").update(png).digest("hex"),row.hashes[key]);
  }
  await $("record").click();
  assert.match(await $("notice").textContent(),/请选择/);
  const mark=async n=>{
    await $("decision").selectOption("待辨认");
    await $("reason").fill("合成测试"+n);
    await $("record").click();
  };
  await mark(1);
  await $("reason").fill("未记录的测试");
  await $("view").selectOption("RH-O");
  assert.equal(await $("view").inputValue(),"SU-O");
  await $("items").locator("button").last().click();
  await $("undo").click();
  assert.equal(await $("reason").inputValue(),"未记录的测试");
  await $("discard").click();
  await mark(2);
  assert.match(await $("position").textContent(),/926, 900/);
  await mark(3);
  await mark(4);
  await $("undo").click();
  assert.equal(await $("reason").inputValue(),"合成测试3");
  const log=JSON.parse(await save("#save"));
  assert.deepEqual(log,["material-review-v1",row.id,[1,2,3].map(n=>[n,"待辨认","合成测试"+n])]);
  await restore(log,/空白/);
  await choose("face","front");
  await restore(log,/不匹配/);
  await choose("face","roof");
  assert.match(await $("progress").textContent(),/3 \/ 3/);
  await page.reload();
  await ready();
  await choose("view","SU-O");
  await choose("face","roof");
  await choose("finish","fault");
  for(const events of [[],[[0,"待辨认","测试"]],[[1,"通过","测试"]],[[1,"待辨认","\u202e测试"]],
      [[2,"待辨认","  "]],Array(511).fill(log[2][0])]) {
    await restore([log[0],row.id,events],/无效/);
  }
  await restore(Buffer.alloc(1024*1024+1),/无效/);
  await restore(Buffer.of(255),/无效/);
  await restore(log,/已恢复/);
  assert.match(await $("progress").textContent(),/3 \/ 3/);
  assert.deepEqual(JSON.parse(await save("#save")),log);
  assert.ok(await fits());
  // 分别改动清单与 PNG 字节。仅篡改临时副本。
  for(const broken of [original.replaceAll('"seed":42','"seed":41'),original.replaceAll("iVBORw0KGgo","iVBORw0KGgX")]) {
    assert.notEqual(broken,original);
    const dir=await mkdtemp(resolve(tmpdir(),"r07a-"));
    const copy=resolve(dir,"test.html");
    await writeFile(copy,broken,{flag:"wx"});
    try {
      permitted=pathToFileURL(copy).href;
      await page.goto(permitted);
      await page.waitForFunction(()=>!document.getElementById("inputs").disabled);
      assert.ok(await page.evaluate(()=>!!crypto.subtle));
      assert.match(await $("notice").textContent(),/未能核对/);
      assert.ok(await page.locator("[data-save=summary]").isDisabled());
      assert.ok(await $("restore").isDisabled());
    } finally {
      await unlink(copy);
      await rmdir(dir);
    }
  }
  assert.deepEqual(errors,[]);
  console.log("PASS 24 校样，桌面及窄屏，逐区记录与撤回，导出与恢复，拒绝错配和篡改");
} finally {
  await browser.close();
}
