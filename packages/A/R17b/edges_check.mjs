import assert from 'node:assert/strict';

export async function checkEdges(page, origin, projection) {
  const $=s=>page.locator(s);
  const route=origin+'/api/studio/edges';
  const run=async()=>{
    const response=page.waitForResponse(route);
    await $('#edges button').click();
    await $('#edgeResult').waitFor();
    const r=await response;
    const digest=await $('#edgeHash').textContent();
    assert.equal(digest,r.headers()['x-edge-sha256']);
    assert.match(digest,/^[0-9a-f]{64}$/);
    assert((await $('#edgeLabel').textContent()).includes(projection));
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    return digest;
  };
  await $('#edgePanel summary').first().click();
  await $('#edgeLow').fill('205');
  await $('#edges button').click();
  assert((await $('#edgeStatus').textContent()).includes('小于'));
  assert(await $('#edgeResult').isHidden());
  await $('#edgeLow').fill('100');
  const first=await run();
  assert((await $('#edgeLabel').textContent()).endsWith('红线叠显'));
  await $('#edgeZoom').click();
  assert.equal(await $('#edgeZoom').getAttribute('aria-pressed'),'true');
  await $('#edgeMode').selectOption('edges');
  assert.equal(await $('#edgeImage').getAttribute('src'),null);
  assert.equal(await $('#edgeHash').textContent(),'');
  assert.equal(await $('#edgeZoom').getAttribute('aria-pressed'),'false');
  assert.equal(await run(),first);
  await $('#edgeLow').fill('30');
  await $('#edgeHigh').fill('75');
  assert(await $('#edgeResult').isHidden());
  await run();
  assert((await $('#edgeLabel').textContent()).includes('30 / 75'));
  await $('#edgeLow').fill('32766');
  await $('#edgeHigh').fill('32767');
  await run();
  assert((await $('#edgeStatus').textContent()).includes('未检测到边缘'));
  await $('#reload').click();
  await $('#image').waitFor();
  assert.equal(await $('#edgeImage').getAttribute('src'),null);
  assert.equal(await $('#edgeHash').textContent(),'');
  assert(await $('#submit').isDisabled());
  // 保留已验证的源图，修改一次回传内容，检查前端不会展示错误的预览。
  await run();
  await page.route(route,async r=>{
    const response=await r.fetch();
    const body=await response.body();
    body[body.length-1]^=1;
    await r.fulfill({response,body});
  });
  await $('#edges button').click();
  await page.waitForFunction(()=>document.querySelector('#edgeStatus').textContent.includes('未能核验'));
  assert.equal(await $('#edgeImage').getAttribute('src'),null);
  assert.equal(await $('#image').getAttribute('src'),null);
  assert.equal(await $('#prompt').textContent(),'');
  assert(await $('#confirm').isDisabled());
  await page.unroute(route);
  await $('#reload').click();
  await $('#image').waitFor();
  await $('#edgePanel summary').first().click();
  console.log('PASS',projection,'Canny overlay and edges, reset, corrupt response rejected');
}
