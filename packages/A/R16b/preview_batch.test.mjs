// 在已安装工程依赖的临时副本内执行。无网络、无真实时钟等待。
import assert from "node:assert/strict";
import {getEventListeners} from "node:events";
import {test} from "node:test";
import {projectCheck} from "./ui/assetPreview.ts";

function fixture(t) {
  const requests = [], timers = [];
  const prior = globalThis.window;
  globalThis.window = {setTimeout(fn,ms) {
    assert.equal(ms,16);
    timers.push(fn);
  }};
  t.after(()=>{if (prior===undefined) delete globalThis.window; else globalThis.window=prior;});
  t.mock.method(globalThis,"fetch",(path,{signal})=>new Promise((resolve,reject)=>{
    const call = {aborts:0,finish:()=>resolve({ok:true,json:async()=>[{asset_id:"a"}]})};
    requests.push(call);
    signal.addEventListener("abort",()=>{call.aborts++;reject(signal.reason);});
    assert.equal(path,"/project/assets");
  }));
  const check = projectCheck("/project");
  function reader() {
    const c = new AbortController();
    const r = {cancel:()=>c.abort(),status:"waiting",listeners:()=>getEventListeners(c.signal,"abort").length};
    r.done = check(c.signal).then(items=>{r.status=items.get("a").asset_id;},e=>{r.status=e.name;});
    return r;
  }
  return {reader,requests,flush:()=>timers.shift()()};
}

test("取消一个读者不阻塞其他读者，也不复用进行中的请求",async t=>{
  const {reader,requests,flush} = fixture(t);
  const a=reader(), b=reader();
  const first=flush();
  assert.equal(requests.length,1);
  a.cancel();
  await Promise.resolve();
  assert.equal(a.status,"AbortError");
  assert.equal(requests[0].aborts,0);
  const c=reader();
  const second=flush();
  assert.equal(requests.length,2);
  requests[1].finish();
  await second;
  await c.done;
  assert.equal(b.status,"waiting");
  requests[0].finish();
  await first;
  await b.done;
  assert.deepEqual([a.status,b.status,c.status],["AbortError","a","a"]);
  assert.deepEqual([a.listeners(),b.listeners(),c.listeners()],[0,0,0]);
});

test("发出前全部取消也要结束所有读者的等待",async t=>{
  const {reader,requests,flush} = fixture(t);
  const a=reader(), b=reader();
  a.cancel();
  b.cancel();
  await flush();
  assert.equal(requests.length,0);
  assert.deepEqual([a.status,b.status],["AbortError","AbortError"]);
});

test("最后一个读者取消时才中止共享请求，且只中止一次",async t=>{
  const {reader,requests,flush} = fixture(t);
  const a=reader(), b=reader();
  const run=flush();
  b.cancel();
  assert.equal(requests[0].aborts,0);
  a.cancel();
  a.cancel();
  await run;
  assert.equal(requests[0].aborts,1);
  assert.deepEqual([a.status,b.status],["AbortError","AbortError"]);
  assert.equal(a.listeners()+b.listeners(),0);
});
test("首批先撤一个再撤最后一个，不能误伤下一批",async t=>{
  const {reader,requests,flush} = fixture(t);
  const a=reader(), b=reader();
  // 半个批次内取消 A，模拟时钟仍未触发首个 16ms 回调。
  a.cancel();
  const first=flush();
  const c=reader();
  const second=flush();
  b.cancel();
  await first;
  assert.deepEqual(requests.map(r=>r.aborts),[1,0]);
  requests[1].finish();
  await second;
  await Promise.all([a.done,b.done,c.done]);
  assert.deepEqual([a.status,b.status,c.status],["AbortError","AbortError","a"]);
  assert.equal(a.listeners()+b.listeners()+c.listeners(),0);
});
