'use strict';
const $ = id => document.getElementById(id);
const token = location.hash.slice(1);
history.replaceState(null, '', '/measure');
const panel = document.querySelector('fieldset');
const canvas = $('image'), ctx = canvas.getContext('2d');
const points = [Array(4).fill(undefined), Array(4).fill(undefined)];
let menu, images, stopped = false, busy = false;
let slot = 0, index = 0, scale, left, top, drag;
const current = () => points[slot][index];

function stop() {
  stopped = true;
  panel.disabled = true;
  $('save').disabled = true;
  images = null;
  canvas.width = 1;
  $('point').replaceChildren();
  $('xy').textContent = '';
  $('status').textContent = '核验失败、授权到期或页面已关闭。请重新打开本机链接。';
}
function active() {
  if (!stopped && menu?.expires != null && Date.now() >= menu.expires * 1000) stop();
  return !stopped && !busy && !!images;
}
window.addEventListener('pagehide', stop);
setInterval(active, 1000);

async function read(id) {
  const r = await fetch('/api/points/' + id, {headers:{'X-Preview':token}, cache:'no-store'});
  if (!r.ok || stopped) throw Error();
  return r;
}
async function original(i) {
  const r = await read(i), view = menu.views[i];
  const bytes = await r.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  if (r.headers.get('X-Source') !== view.binding ||
      Array.from(hash, b => b.toString(16).padStart(2, '0')).join('') !== view.sha256) throw Error();
  const img = new Image();
  img.src = URL.createObjectURL(new Blob([bytes], {type:'image/png'}));
  try {
    await img.decode();
    if (img.naturalWidth !== view.width || img.naturalHeight !== view.height) throw Error();
    return img;
  } finally { URL.revokeObjectURL(img.src); }
}

function draw() {
  if (!active()) return;
  const {width, height} = canvas, img = images[slot];
  const w = scale * img.naturalWidth, h = scale * img.naturalHeight;
  left = w <= width ? (width-w)/2 : Math.min(0, Math.max(width-w, left));
  top = h <= height ? (height-h)/2 : Math.min(0, Math.max(height-h, top));
  ctx.clearRect(0, 0, width, height);
  ctx.imageSmoothingEnabled = scale < 1;
  ctx.drawImage(img, left, top, w, h);
  points[slot].forEach((p, i) => {
    if (!p) return;
    const x = left + scale*p[0], y = top + scale*p[1];
    ctx.beginPath();
    ctx.arc(x, y, 8, 0, 2*Math.PI);
    ctx.moveTo(x-12, y); ctx.lineTo(x+12, y);
    ctx.moveTo(x, y-12); ctx.lineTo(x, y+12);
    ctx.lineWidth = 4; ctx.strokeStyle = '#fff'; ctx.stroke();
    ctx.lineWidth = 2; ctx.strokeStyle = i === index ? '#b51712' : '#16509f'; ctx.stroke();
  });
}
function fit() {
  if (!active()) return;
  drag = null;
  canvas.width = canvas.clientWidth;
  canvas.height = canvas.clientHeight;
  const v = menu.views[slot];
  scale = Math.min(canvas.width/v.width, canvas.height/v.height);
  left = top = 0;
  draw();
}
function center(x, y) {
  left = canvas.width/2 - x*scale;
  top = canvas.height/2 - y*scale;
  draw();
}
function zoom(factor) {
  if (!active()) return;
  const p = current() || [(canvas.width/2-left)/scale, (canvas.height/2-top)/scale];
  const v = menu.views[slot];
  const min = Math.min(canvas.width/v.width, canvas.height/v.height);
  scale = Math.max(min, Math.min(32, scale*factor));
  center(...p);
}
$('plus').onclick = () => zoom(2);
$('minus').onclick = () => zoom(.5);
$('fit').onclick = fit;
window.addEventListener('resize', fit);

function complete() {
  return points.every(row => row.every(p => p !== undefined));
}
function update() {
  if (!active()) return;
  const p = current();
  $('xy').textContent = p ? p.map(x => x.toFixed(2)).join(', ') + ' px' :
    p === null ? '无法辨认' : '待测';
  $('point').replaceChildren(...menu.views[slot].labels.map((label, i) => {
    const a = points[slot][i];
    return new Option(label + (a ? ' · 已测' : a === null ? ' · 无法辨认' : ' · 待测'), i);
  }));
  $('point').selectedIndex = index;
  $('progress').textContent = points.map((row, i) =>
    (i ? '正投影 ' : '透视 ') + row.filter(p => p !== undefined).length + '/4').join(' · ');
  $('confirm').disabled = !complete();
  $('save').disabled = !complete() || !$('confirm').checked;
  draw();
}
$('view').onchange = () => {
  slot = $('view').selectedIndex;
  index = 0;
  fit();
  update();
};
$('point').onchange = () => {
  index = $('point').selectedIndex;
  if (current()) center(...current());
  update();
};
$('confirm').onchange = update;

function setPoint(p) {
  if (!active()) return;
  if (p) {
    const v = menu.views[slot];
    if (!(0 <= p[0] && p[0] < v.width && 0 <= p[1] && p[1] < v.height)) return;
    if (points[slot].some((a,i) => i !== index && a && a[0] === p[0] && a[1] === p[1])) {
      $('confirm').checked = false;
      update();
      $('status').textContent = '此位置已有其他定位点，请重新核对。';
      return;
    }
  }
  $('status').textContent = '记录已更新，尚未导出。';
  points[slot][index] = p;
  $('confirm').checked = false;
  update();
}
$('unknown').onclick = () => setPoint(null);
$('clear').onclick = () => setPoint(undefined);
canvas.onkeydown = e => {
  const step = {ArrowLeft:[-1,0], ArrowRight:[1,0], ArrowUp:[0,-1], ArrowDown:[0,1]}[e.key];
  if (active() && step && current()) {
    e.preventDefault();
    setPoint(current().map((x,i) => x + step[i]*.25));
    center(...current());
  }
};
canvas.onpointerdown = e => {
  if (!active() || !e.isPrimary || e.button !== 0) return;
  canvas.focus({preventScroll:true});
  canvas.setPointerCapture(e.pointerId);
  drag = {id:e.pointerId, x:e.clientX, y:e.clientY, left, top};
};
canvas.onpointermove = e => {
  if (!drag || drag.id !== e.pointerId) return;
  const dx = e.clientX-drag.x, dy = e.clientY-drag.y;
  if (drag.moved || Math.hypot(dx,dy) > 3) {
    drag.moved = true;
    left = drag.left + dx;
    top = drag.top + dy;
    draw();
  }
};
canvas.onlostpointercapture = () => { drag = null; };
canvas.onpointerup = e => {
  if (!drag || drag.id !== e.pointerId || drag.moved || !active()) return;
  const rect = canvas.getBoundingClientRect();
  setPoint([((e.clientX-rect.left)*canvas.width/rect.width-left)/scale,
            ((e.clientY-rect.top)*canvas.height/rect.height-top)/scale]);
};

$('save').onclick = async () => {
  if (!active() || !complete() || !$('confirm').checked) return;
  busy = panel.disabled = true;
  try {
    const latest = await (await read('info')).json();
    if (JSON.stringify(latest) !== JSON.stringify(menu)) throw Error();
    busy = false;
    if (!active()) return;
    const record = {format:menu.format, views:menu.views.map((v,i) =>
      ({binding:v.binding, points:points[i]}))};
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(record)], {type:'application/json'}));
    a.download = 'points-' + menu.views[0].host + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    panel.disabled = $('confirm').checked = false;
    $('status').textContent = '已请求下载，请在本机检查 JSON 文件。';
    fit();
    update();
  } catch { stop(); }
};

async function start() {
  menu = await (await read('info')).json();
  const pair = [await original(0), await original(1)];
  if (stopped) return;
  images = pair;
  if (!active()) return;
  $('host').textContent = menu.views[0].host === 'rhino' ? 'Rhino' : 'SketchUp';
  $('status').textContent = '两张原图已核对，尚未记录。';
  panel.disabled = false;
  fit();
  update();
}
start().catch(stop);
