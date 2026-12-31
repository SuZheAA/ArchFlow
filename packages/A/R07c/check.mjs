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
    assert.equal(await page.locator("[data-file=manifest]").isDisabled(),false);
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
    assert.match(await $("status").textContent(),pattern);
  }
  const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
  await page.goto(url);
  await ready();
  assert.match(await $("status").textContent(),/已核对/);
  assert.ok(await fits());
  const at=async()=>JSON.parse("["+((await $("point").textContent()).match(/\((\d+, \d+)\)/)[1])+"]");
  const frame=async id=>$(id).evaluate(c=>c.toDataURL("image/png"));
  const mode=async key=>page.locator("[data-mode="+key+"]").click();
  const rows=new Map();
  await page.locator("summary").click();
  for(const view of ["RH-P","RH-O","SU-P","SU-O"]) {
    await choose("view",view);
    for(const example of ["normal","exercise"]) {
      await choose("exercise",example);
      const row=JSON.parse(await save("[data-file=manifest]"));
      const spec=row.spec;
      assert.equal(spec.source.case,view);
      assert.equal(spec.example,example);
      assert.ok(!rows.has(row.id));
      rows.set(row.id,spec);
      assert.equal(await $("notice").isVisible(),example==="exercise");
      for(const side of ["A","B"]) {
        assert.ok((await $("count"+side).textContent()).includes(spec.expected[side].toLocaleString("en-US")));
      }
      await mode("parent");
      assert.ok((await frame("left"))===(await frame("right")));
      await mode("ground");
      assert.ok((await frame("left"))!==(await frame("right")));
      await $("spot").click();
      assert.match(await $("rgbA").textContent(),/投影内/);
      assert.match(await $("rgbB").textContent(),/投影外/);
      await $("spot").click();
      assert.match(await $("rgbA").textContent(),/投影外/);
      assert.match(await $("rgbB").textContent(),/投影内/);
      if(example==="exercise") {
        await $("artifact").click();
        assert.deepEqual(await at(),spec.artifact);
        assert.match(await $("rgbB").textContent(),/194, 36, 116/);
      }
    }
  }
  assert.equal(rows.size,8);
  const row=JSON.parse(await save("[data-file=manifest]"));
  for(const key of ["parent","left","right","maskA","maskB"]) {
    const png=await save("[data-file="+key+"]");
    assert.equal(png.readUInt32BE(16),1024);
    assert.equal(png.readUInt32BE(20),1024);
    assert.equal(createHash("sha256").update(png).digest("hex"),row.spec.hashes[key]);
  }
  await $("zoom").selectOption("0");
  const before=await frame("left");
  await $("toggle").click();
  assert.ok(before!==await frame("left"));
  await $("toggle").click();
  await $("right").click();
  const pos=await at();
  assert.ok(pos.every(c=>Math.abs(c-512)<=2));
  await $("right").press("Shift+ArrowRight");
  await $("right").press("ArrowUp");
  assert.deepEqual(await at(),[pos[0]+10,pos[1]-1]);
  await $("add").click();
  assert.match(await $("status").textContent(),/选择现象/);
  const mark=async(kind,why)=>{
    await $("category").selectOption(kind);
    await $("why").fill(why);
    await $("add").click();
  };
  await $("artifact").click();
  await mark("生成伪影","合成练习 · 异色");
  await $("spot").click();
  const location=await at();
  await mode("ground");
  await mark("阴影冲突","合成练习 · 错位");
  assert.match(await $("status").textContent(),/切回/);
  await $("view").selectOption("RH-O");
  await $("left").press("ArrowDown");
  await $("undo").click();
  assert.equal(await $("view").inputValue(),"SU-O");
  assert.deepEqual(await at(),location);
  assert.equal(await $("why").inputValue(),"合成练习 · 错位");
  await mode("pair");
  await $("add").click();
  await mark("待辨认","临时观察");
  await $("undo").click();
  const log=JSON.parse(await save("#save"));
  assert.deepEqual(log,["light-observations-v1",row.id,[
    ["B",...row.spec.artifact,"生成伪影","合成练习 · 异色"],["B",...location,"阴影冲突","合成练习 · 错位"]
  ]]);
  await restore(log,/空白/);
  await choose("exercise","normal");
  await restore(log,/不匹配/);
  await choose("exercise","exercise");
  assert.deepEqual(JSON.parse(await save("#save")),log);
  await page.reload();
  await ready();
  await choose("view","SU-O");
  await choose("exercise","exercise");
  for(const entry of [["B",0,1024,"待辨认","a"],["C",0,0,"待辨认","a"],["B",.5,1,"待辨认","a"],
      ["B",1,1,"通过","a"],["B",1,1,"待辨认","\u202eabc"],["A",1,1,"待辨认","  "]]) {
    await restore([log[0],row.id,[entry]],/无效/);
  }
  await restore([log[0],row.id,Array(257).fill(log[2][0])],/无效/);
  await restore(Buffer.alloc(1024*1024+1),/无效/);
  await restore(Buffer.of(255),/无效/);
  await restore(log,/已恢复/);
  assert.deepEqual(JSON.parse(await save("#save")),log);
  for(const width of [390,320,1280]) {
    await page.setViewportSize({width,height:840});
    await $("marks").locator("button").first().click();
    assert.deepEqual(await at(),row.spec.artifact);
    assert.equal(await $("zoom").inputValue(),"4");
    assert.ok(await fits());
  }
  // 分别改动清单与 PNG 字节。仅篡改临时副本。
  for(const broken of [original.replaceAll('"seed":42','"seed":41'),original.replaceAll("iVBORw0KGgo","iVBORw0KGgX")]) {
    assert.notEqual(broken,original);
    const dir=await mkdtemp(resolve(tmpdir(),"r07c-"));
    const copy=resolve(dir,"test.html");
    await writeFile(copy,broken,{flag:"wx"});
    try {
      permitted=pathToFileURL(copy).href;
      await page.goto(permitted);
      await page.waitForFunction(()=>!document.getElementById("inputs").disabled);
      assert.ok(await page.evaluate(()=>!!crypto.subtle));
      assert.match(await $("status").textContent(),/核对失败/);
      assert.ok(await page.locator("[data-file=manifest]").isDisabled());
      assert.ok(await $("restore").isDisabled());
    } finally {
      await unlink(copy);
      await rmdir(dir);
    }
  }
  assert.deepEqual(errors,[]);
  console.log("PASS 8 组光影，四种宽度，定位及标记与撤回，导出与恢复，拒绝错配和篡改");
} finally {
  await browser.close();
}
