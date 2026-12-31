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

let until, timer;
function stop() {
  stopped = true;
  clearTimeout(timer);
  panel.disabled = true;
  $('save').disabled = $('confirm').disabled = true;
  $('confirm').checked = false;
  menu = images = drag = null;
  points.forEach(row => row.fill(undefined));
  canvas.width = 1;
  $('point').replaceChildren();
  for (const id of ['xy', 'host', 'progress']) $(id).textContent = '';
  $('status').textContent = '核验失败、授权到期或页面已关闭。请重新打开本机链接。';
}
function remaining() {
  return until ? Math.min(until.wall - Date.now(), until.tick - performance.now()) : Infinity;
}
function allowed() {
  if (!stopped && remaining() <= 0) stop();
  return !stopped;
}
function watch() {
  clearTimeout(timer);
  if (allowed() && until) timer = setTimeout(watch, Math.max(1, Math.min(1000, remaining())));
}
function active() {
  return allowed() && !busy && !!images;
}
window.addEventListener('pagehide', stop);
window.addEventListener('pageshow', watch);
document.addEventListener('visibilitychange', watch);

async function read(id) {
  if (!allowed()) throw Error();
  const r = await fetch('/api/points/' + id, {headers:{'X-Preview':token}, cache:'no-store'});
  if (!r.ok || !allowed()) throw Error();
  return r;
}
async function original(i) {
  const r = await read(i), view = menu.views[i];
  const bytes = await r.arrayBuffer();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
  if (!allowed() || r.headers.get('X-Source') !== view.binding ||
      Array.from(hash, b => b.toString(16).padStart(2, '0')).join('') !== view.sha256) throw Error();
  const img = new Image();
  img.src = URL.createObjectURL(new Blob([bytes], {type:'image/png'}));
  try {
    await img.decode();
    if (!allowed() || img.naturalWidth !== view.width || img.naturalHeight !== view.height) throw Error();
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
    if (current()) center(...current());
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

// 在申请原图前核对两份登记。投影切换和点位索引按这个固定顺序工作。
function checkMenu(data) {
  if (data.format !== 'archflow.source-points.1' || !Array.isArray(data.views) ||
      data.views.length !== 2 || !Object.hasOwn(data, 'expires') ||
      (data.expires !== null && (!Number.isFinite(data.expires) ||
        data.expires * 1000 <= Date.now() || data.expires * 1000 > Number.MAX_SAFE_INTEGER))) throw Error();
  const [first, second] = data.views;
  if (!['rhino', 'sketchup'].includes(first.host) || first.host !== second.host ||
      first.projection !== 'perspective' || second.projection !== 'orthographic' ||
      first.binding === second.binding) throw Error();
  for (const view of data.views) {
    if (!Array.isArray(view.labels) || view.labels.length !== 4 || new Set(view.labels).size !== 4 ||
        !view.labels.every(name => typeof name === 'string' && name.trim()) ||
        ![view.binding, view.sha256].every(id => typeof id === 'string' && /^[a-f0-9]{64}$/.test(id)) ||
        ![view.width, view.height].every(n => Number.isSafeInteger(n) && n > 0)) throw Error();
  }
}

async function start() {
  // 从请求登记前开始计时。初读、取图与解码不能因系统时间回拨而延长期限。
  const tick = performance.now(), wall = Date.now();
  const reply = await read('info');
  const data = await reply.json();
  if (stopped) return;
  checkMenu(data);
  if (data.expires !== null) {
    const raw = reply.headers.get('X-Preview-Remaining-Ms');
    const budget = Number(raw);
    if (raw !== null && (!Number.isSafeInteger(budget) || budget <= 0)) throw Error();
    const end = Math.min(data.expires * 1000, raw === null ? Infinity : wall + budget);
    until = {wall:end, tick:tick + (end - wall)};
    watch();
    if (stopped) return;
  }
  menu = data;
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
