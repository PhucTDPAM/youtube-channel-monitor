'use strict';

const view = document.getElementById('view');
const banner = document.getElementById('banner');
const tooltip = document.getElementById('tooltip');
const scanBtn = document.getElementById('scan-btn');
const themeBtn = document.getElementById('theme-btn');
const sizeBtn = document.getElementById('size-btn');
const scanSummary = document.getElementById('scan-summary');
const hiddenCount = document.getElementById('hidden-count');
const SVG_NS = 'http://www.w3.org/2000/svg';
const STALE_HOURS = 3;
const LARGE_ZOOM = 1.15;
/* Nhóm suy ra từ tên kênh; thứ tự có ý nghĩa, luật đầu tiên khớp sẽ thắng. */
const CHANNEL_GROUPS = [
  ['RoboSquad', /robo[\s_]*squad/i],
  ['BonBon', /bon\s*bon/i],
  ['BiBiBerry', /bibiberry/i],
  ['Thí nghiệm', /experiment|eksperimen|eruption/i],
  ['Búp bê', /doll/i],
  ['Đồ chơi và mở hộp', /unbox|toy/i],
  ['Mini và làm bánh', /mini|bake|jelly|cake/i],
  ['Khỉ con', /monkey|猴/i],
];
function groupOf(name) {
  const hit = CHANNEL_GROUPS.find(([, re]) => re.test(name || ''));
  return hit ? hit[0] : 'Khác';
}

const DETAIL = {
  PRIVATE: { label: 'Riêng tư', dot: 'serious' },
  REMOVED: { label: 'Đã xoá hoặc bị gỡ', dot: 'critical' },
  UNKNOWN: { label: 'Chưa rõ', dot: '' },
  NOT_LISTED: { label: 'Công khai, rời uploads', dot: 'warning' },
};
const fmtNumber = new Intl.NumberFormat('vi-VN');
const fmtPercent = new Intl.NumberFormat('vi-VN', { style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 });
const fmtCompact = new Intl.NumberFormat('vi-VN', { notation: 'compact', maximumFractionDigits: 1 });
const WEEKDAY = ['Chủ nhật', 'Thứ Hai', 'Thứ Ba', 'Thứ Tư', 'Thứ Năm', 'Thứ Sáu', 'Thứ Bảy'];

/* Mọi dữ liệu đi qua textContent/setAttribute nên tiêu đề video không thể chèn mã. */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'value') node.value = value;
    else if (key === 'checked') node.checked = Boolean(value);
    else if (value === true) node.setAttribute(key, '');
    else node.setAttribute(key, value);
  }
  node.append(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false)
    .map((c) => (c instanceof Node ? c : document.createTextNode(String(c)))));
  return node;
}
function svg(tag, attrs = {}, text) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function show(...nodes) { view.replaceChildren(...nodes.filter((n) => n !== null && n !== undefined && n !== false)); }

/* Định dạng */
function num(value) { return value === null || value === undefined ? '–' : fmtNumber.format(value); }
function dt(value) {
  if (!value) return '–';
  const m = value.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  return m ? `${m[3]}/${m[2]}/${m[1]} ${m[4]}:${m[5]}` : value;
}
function views(value) { return `${fmtCompact.format(value)} lượt xem`; }
function hm(value) { return value ? value.slice(11, 16) : '–'; }
function shortDay(day) { const m = day.split('-'); return `${m[2]}/${m[1]}`; }
function utcToVn(iso) {
  if (!iso) return null;
  return new Date(new Date(iso).getTime() + 7 * 3600e3).toISOString().slice(0, 19).replace('T', ' ');
}
function vnToday() { return new Date(Date.now() + 7 * 3600e3).toISOString().slice(0, 10); }
function shiftDay(day, delta) {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + delta);
  return d.toISOString().slice(0, 10);
}
function longDay(day) {
  const d = new Date(`${day}T00:00:00Z`);
  return `${WEEKDAY[d.getUTCDay()]}, ${shortDay(day)}/${day.slice(0, 4)}`;
}
function dayLabel(day) {
  if (day === vnToday()) return `Hôm nay, ${shortDay(day)}`;
  if (day === shiftDay(vnToday(), -1)) return `Hôm qua, ${shortDay(day)}`;
  return longDay(day);
}
function hoursSince(vnTime) {
  return (Date.now() - new Date(`${vnTime.slice(0, 19).replace(' ', 'T')}+07:00`).getTime()) / 3600e3;
}
function ago(vnTime) {
  if (!vnTime) return '–';
  const h = hoursSince(vnTime);
  if (h < 1 / 60) return 'vừa xong';
  if (h < 1) return `${Math.floor(h * 60)} phút trước`;
  if (h < 24) return `${Math.floor(h)} giờ trước`;
  const days = Math.floor(h / 24);
  if (days < 60) return `${days} ngày trước`;
  if (days < 730) return `${Math.floor(days / 30)} tháng trước`;
  return `${Math.floor(days / 365)} năm trước`;
}
function timeAgo(vnTime) { return el('span', { title: dt(vnTime) }, ago(vnTime)); }

/* Thành phần giao diện */
function badge(info) { return el('span', { class: 'badge' }, el('span', { class: `dot ${info.dot}` }), info.label); }
function detailOf(row) { return row.status === 'PUBLIC_NOT_LISTED' ? 'NOT_LISTED' : (row.detail || 'UNKNOWN'); }
function watchUrl(id) { return `https://www.youtube.com/watch?v=${encodeURIComponent(id)}`; }
function external(url, ...children) { return el('a', { href: url, target: '_blank', rel: 'noopener noreferrer' }, ...children); }
function channelHref(id) { return `#channel/${encodeURIComponent(id)}`; }
function scanState(x) {
  if (!x.active) return badge({ label: 'Ngừng theo dõi', dot: '' });
  if (x.last_scan_status === 'ERROR') return el('span', { title: x.last_error || '' }, badge({ label: '⚠ Lỗi quét', dot: 'critical' }));
  if (!x.last_scan_at) return badge({ label: 'Chưa quét', dot: 'warning' });
  return badge({ label: 'Bình thường', dot: 'good' });
}
function chips(options, current, onChange) {
  const box = el('div', { class: 'chips', role: 'group' });
  function draw(active) {
    box.replaceChildren(...options.map((o) => el('button', {
      type: 'button',
      class: 'chip',
      'aria-pressed': String(o.value === active),
      onclick: () => { draw(o.value); onChange(o.value); },
    }, o.label, o.count === undefined ? null : el('b', {}, num(o.count)))));
  }
  draw(current);
  return box;
}
function videoCard(row, { channel = true } = {}) {
  const when = utcToVn(row.published_at);
  const card = external(watchUrl(row.video_id),
    el('img', { src: `https://i.ytimg.com/vi/${encodeURIComponent(row.video_id)}/mqdefault.jpg`, alt: '', loading: 'lazy' }),
    el('div', { class: 'body' },
      el('div', { class: 'video-title' }, row.title || row.video_id),
      el('div', { class: 'sub' }, [channel ? row.channel_name : null, when ? (channel ? hm(when) : dt(when)) : null, row.views === null || row.views === undefined ? null : views(row.views)].filter(Boolean).join(' · ')),
      row.status === 'IN_UPLOADS' ? null : el('div', { class: 'sub' }, badge(DETAIL[detailOf(row)]))));
  card.className = 'video-card';
  return card;
}

async function api(path, options) {
  if (window.staticApi) return window.staticApi(path, options);
  const res = await fetch(path, options);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Lỗi ${res.status}`);
  return data;
}
function send(path, method, body) {
  return api(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
}

function tableCell(col, row) {
  const raw = row[col.key];
  const zero = col.num && !col.render && (raw === 0 || raw === null || raw === undefined);
  const value = col.render ? col.render(row) : (zero ? '–' : (col.num ? num(raw) : (raw ?? '–')));
  return el('td', { class: `${col.num ? 'num ' : ''}${col.class || ''}${zero ? ' dim' : ''}` }, value);
}

/* Bảng dùng chung: cols = [{key, label, num, sort, render, class, help}] */
function dataTable(cols, rows, { initialSort, rowHref, empty = 'Không có dữ liệu' } = {}) {
  const wrap = el('div', { class: 'table-wrap' });
  let sortKey = initialSort ? initialSort.key : null;
  let dir = initialSort ? initialSort.dir : 1;
  function draw() {
    const sorted = [...rows];
    if (sortKey) {
      const col = cols.find((c) => c.key === sortKey);
      const get = col.sort || ((r) => r[sortKey]);
      sorted.sort((a, b) => {
        const x = get(a); const y = get(b);
        if (x === y) return 0;
        if (x === null || x === undefined) return 1;
        if (y === null || y === undefined) return -1;
        return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), 'vi')) * dir;
      });
    }
    const head = el('tr', {}, cols.map((col) => {
      const sortable = col.key && col.sortable !== false;
      const aria = sortKey === col.key ? (dir > 0 ? 'ascending' : 'descending') : undefined;
      return el('th', {
        class: `${col.num ? 'num ' : ''}${sortable ? 'sortable ' : ''}${col.class || ''}`,
        'aria-sort': aria,
        scope: 'col',
        title: col.help,
        onclick: sortable ? () => {
          if (sortKey === col.key) dir = -dir; else { sortKey = col.key; dir = col.num ? -1 : 1; }
          draw();
        } : undefined,
      }, col.label + (aria ? (dir > 0 ? ' ▲' : ' ▼') : ''));
    }));
    const body = sorted.length ? sorted.map((row) => el('tr', {
      class: rowHref ? 'click' : undefined,
      onclick: rowHref ? (e) => { if (!e.target.closest('a,button,input,select')) location.hash = rowHref(row); } : undefined,
    }, cols.map((col) => tableCell(col, row)))) : [el('tr', {}, el('td', { colspan: cols.length }, el('div', { class: 'empty' }, empty)))];
    wrap.replaceChildren(el('table', {}, el('thead', {}, head), el('tbody', {}, body)));
  }
  draw();
  return wrap;
}

/* Biểu đồ cột */
function showTip(event, title, rows) {
  tooltip.replaceChildren(el('strong', {}, title), ...rows.map(([k, v]) => el('div', {}, el('span', {}, k), el('b', {}, v))));
  tooltip.hidden = false;
  const box = tooltip.getBoundingClientRect();
  const zoom = document.documentElement.dataset.size === 'large' ? LARGE_ZOOM : 1;
  tooltip.style.left = `${Math.max(8, Math.min(event.clientX + 14, window.innerWidth - box.width - 8)) / zoom}px`;
  tooltip.style.top = `${Math.max(8, Math.min(event.clientY + 14, window.innerHeight - box.height - 8)) / zoom}px`;
}
function hideTip() { tooltip.hidden = true; }
function niceMax(value) {
  if (value <= 4) return 4;
  const mag = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 4, 6, 8, 10]) if (value <= step * mag) return step * mag;
  return 10 * mag;
}
function barPath(x, y, w, h) {
  const r = Math.min(4, h, w / 2);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}
function dailyChart(container, daysDesc) {
  const days = [...daysDesc].reverse().slice(-21);
  function draw() {
    const width = Math.max(container.clientWidth, 280);
    const height = 220;
    const m = { top: 22, right: 8, bottom: 26, left: 32 };
    const plotH = height - m.top - m.bottom;
    const plotW = width - m.left - m.right;
    const max = niceMax(Math.max(1, ...days.flatMap((d) => [d.new, d.hidden])));
    const yOf = (v) => m.top + plotH - (v / max) * plotH;
    const root = svg('svg', { viewBox: `0 0 ${width} ${height}`, height, role: 'img', 'aria-label': 'Số video mới và video ẩn theo ngày' });
    for (let i = 0; i <= 4; i += 1) {
      const v = (max / 4) * i;
      root.append(svg('line', { x1: m.left, x2: width - m.right, y1: yOf(v), y2: yOf(v), class: i ? 'grid' : 'base' }));
      root.append(svg('text', { x: m.left - 6, y: yOf(v) + 4, 'text-anchor': 'end' }, fmtNumber.format(v)));
    }
    const band = plotW / Math.max(days.length, 1);
    const bar = Math.min(24, Math.max(3, (band - 12) / 2));
    days.forEach((d, i) => {
      const cx = m.left + band * i + band / 2;
      [[d.new, 'bar-new', cx - bar - 1], [d.hidden, 'bar-hide', cx + 1]].forEach(([v, cls, x]) => {
        if (v <= 0) return;
        root.append(svg('path', { d: barPath(x, yOf(v), bar, yOf(0) - yOf(v)), class: cls }));
        if (days.length <= 10) root.append(svg('text', { x: x + bar / 2, y: yOf(v) - 5, 'text-anchor': 'middle', class: 'value' }, v));
      });
      if (days.length <= 12 || i % 2 === 0) root.append(svg('text', { x: cx, y: height - 8, 'text-anchor': 'middle' }, shortDay(d.day)));
      const hit = svg('rect', { x: m.left + band * i, y: m.top, width: band, height: plotH, class: 'hit' });
      const rows = [['Video mới', d.new], ['Video ẩn', d.hidden], ['Xuất hiện lại', d.reappeared]];
      if (d.baseline) rows.push(['Dữ liệu nền', d.baseline]);
      hit.addEventListener('mousemove', (e) => showTip(e, dayLabel(d.day), rows));
      hit.addEventListener('mouseleave', hideTip);
      root.append(hit);
    });
    container.replaceChildren(root);
  }
  draw();
  return draw;
}

/* Biểu đồ đường một chuỗi theo thời gian. points = [{at, value}] */
function lineChart(container, points, seriesName) {
  const data = points.filter((p) => p.value !== null && p.value !== undefined)
    .map((p) => ({ ...p, t: new Date(`${p.at.slice(0, 19).replace(' ', 'T')}+07:00`).getTime() }));
  function draw() {
    if (data.length < 2) {
      container.replaceChildren(el('div', { class: 'empty' }, data.length
        ? `Mới có một mốc: ${num(data[0].value)} (${dt(data[0].at)}). Biểu đồ sẽ hiện sau lần số liệu thay đổi tiếp theo.`
        : 'Chưa có dữ liệu. Số liệu được lưu từ đợt quét đầu tiên có khoá API.'));
      return;
    }
    const width = Math.max(container.clientWidth, 280);
    const height = 220;
    const m = { top: 16, right: 70, bottom: 26, left: 52 };
    const plotW = width - m.left - m.right;
    const plotH = height - m.top - m.bottom;
    const values = data.map((d) => d.value);
    const low = Math.min(...values);
    const high = Math.max(...values);
    const pad = Math.max((high - low) * 0.1, 1);
    const y0 = Math.max(0, low - pad);
    const y1 = high + pad;
    const t0 = data[0].t;
    const t1 = data[data.length - 1].t;
    const xOf = (t) => m.left + (t1 === t0 ? 0 : ((t - t0) / (t1 - t0)) * plotW);
    const yOf = (v) => m.top + plotH - ((v - y0) / (y1 - y0)) * plotH;
    const root = svg('svg', { viewBox: `0 0 ${width} ${height}`, height, role: 'img', 'aria-label': `${seriesName} theo thời gian` });
    const ticks = [0, 1, 2, 3].map((i) => y0 + ((y1 - y0) / 3) * i);
    /* Số gần nhau thì tăng chữ số thập phân để các nhãn trục không trùng nhau. */
    const axisFmt = [1, 2, 3].map((digits) => new Intl.NumberFormat('vi-VN', { notation: 'compact', maximumFractionDigits: digits }))
      .find((f) => new Set(ticks.map((v) => f.format(v))).size === ticks.length) || fmtNumber;
    ticks.forEach((v, i) => {
      root.append(svg('line', { x1: m.left, x2: m.left + plotW, y1: yOf(v), y2: yOf(v), class: i ? 'grid' : 'base' }));
      root.append(svg('text', { x: m.left - 6, y: yOf(v) + 4, 'text-anchor': 'end' }, axisFmt.format(v)));
    });
    [t0, (t0 + t1) / 2, t1].forEach((t, i) => {
      const label = new Date(t + 7 * 3600e3).toISOString();
      root.append(svg('text', { x: xOf(t), y: height - 8, 'text-anchor': ['start', 'middle', 'end'][i] }, `${label.slice(8, 10)}/${label.slice(5, 7)} ${label.slice(11, 16)}`));
    });
    const line = data.map((d, i) => `${i ? 'L' : 'M'}${xOf(d.t)},${yOf(d.value)}`).join('');
    root.append(svg('path', { d: `${line}L${xOf(t1)},${yOf(y0)}L${xOf(t0)},${yOf(y0)}Z`, class: 'line-area' }));
    root.append(svg('path', { d: line, class: 'line-main' }));
    const last = data[data.length - 1];
    root.append(svg('circle', { cx: xOf(last.t), cy: yOf(last.value), r: 4, class: 'line-dot' }));
    root.append(svg('text', { x: xOf(last.t) + 8, y: yOf(last.value) + 4, class: 'value' }, fmtCompact.format(last.value)));
    const cross = svg('line', { y1: m.top, y2: m.top + plotH, class: 'cross', visibility: 'hidden' });
    const marker = svg('circle', { r: 4, class: 'line-dot', visibility: 'hidden' });
    root.append(cross, marker);
    const hit = svg('rect', { x: m.left, y: m.top, width: plotW, height: plotH, class: 'hit-line' });
    hit.addEventListener('mousemove', (e) => {
      const box = root.getBoundingClientRect();
      const x = ((e.clientX - box.left) / box.width) * width;
      const nearest = data.reduce((a, b) => (Math.abs(xOf(b.t) - x) < Math.abs(xOf(a.t) - x) ? b : a));
      cross.setAttribute('x1', xOf(nearest.t)); cross.setAttribute('x2', xOf(nearest.t)); cross.setAttribute('visibility', 'visible');
      marker.setAttribute('cx', xOf(nearest.t)); marker.setAttribute('cy', yOf(nearest.value)); marker.setAttribute('visibility', 'visible');
      showTip(e, dt(nearest.at), [[seriesName, num(nearest.value)]]);
    });
    hit.addEventListener('mouseleave', () => { cross.setAttribute('visibility', 'hidden'); marker.setAttribute('visibility', 'hidden'); hideTip(); });
    root.append(hit);
    container.replaceChildren(root);
  }
  draw();
  return draw;
}

/* Bảng gộp kênh theo nhóm; bấm vào nhóm để xem từng kênh. */
function groupTable(cols, rows, openGroups, openAll, redraw) {
  const groups = new Map();
  rows.forEach((c) => {
    const key = groupOf(c.name);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(c);
  });
  const sumOf = (list, key) => list.reduce((t, c) => t + (c[key] || 0), 0);
  const summaries = [...groups].map(([name, list]) => {
    const pub = sumOf(list, 'public_count');
    const hid = sumOf(list, 'hidden_count');
    return {
      name, list, public_count: pub, hidden_count: hid, hidden_rate: pub + hid ? hid / (pub + hid) : 0,
      new_hidden: sumOf(list, 'new_hidden'), new_public: sumOf(list, 'new_public'), views_24h: sumOf(list, 'views_24h'),
    };
  }).sort((a, b) => (a.name === 'Khác') - (b.name === 'Khác') || b.new_hidden - a.new_hidden || b.hidden_count - a.hidden_count);
  const body = [];
  summaries.forEach((g) => {
    const open = openAll || openGroups.has(g.name);
    const toggle = () => { if (openGroups.has(g.name)) openGroups.delete(g.name); else openGroups.add(g.name); redraw(); };
    body.push(el('tr', { class: 'group-row', onclick: (e) => { if (!e.target.closest('button')) toggle(); } }, cols.map((col, i) => (i === 0
      ? el('td', {}, el('button', { type: 'button', class: 'group-toggle', 'aria-expanded': String(open), onclick: toggle }, el('span', { class: 'chev', 'aria-hidden': 'true' }, open ? '▾' : '▸'), g.name), el('span', { class: 'sub' }, ` ${g.list.length} kênh`))
      : tableCell(col, g)))));
    if (open) {
      [...g.list].sort((a, b) => b.new_hidden - a.new_hidden || b.hidden_count - a.hidden_count || (a.name || '').localeCompare(b.name || '', 'vi')).forEach((c) => {
        body.push(el('tr', { class: 'click child-row', onclick: (e) => { if (!e.target.closest('a,button')) location.hash = channelHref(c.channel_id); } }, cols.map((col) => tableCell(col, c))));
      });
    }
  });
  return el('div', { class: 'table-wrap' }, el('table', {},
    el('thead', {}, el('tr', {}, cols.map((col) => el('th', { class: `${col.num ? 'num ' : ''}${col.class || ''}`, scope: 'col', title: col.help }, col.label)))),
    el('tbody', {}, body)));
}

function rateCell(x, maxRate) {
  const fill = el('span', { class: 'fill' });
  fill.style.width = `${maxRate ? (x.hidden_rate / maxRate) * 100 : 0}%`;
  return el('div', { class: 'rate' }, el('span', { class: 'track hide-sm', 'aria-hidden': 'true' }, fill), el('span', { class: 'pct' }, x.hidden_rate ? fmtPercent.format(x.hidden_rate) : '–'));
}
function channelNameCell(x) {
  const flag = x.last_scan_status === 'ERROR' ? el('span', { title: x.last_error || 'Lỗi quét' }, ' ⚠') : null;
  return el('span', {}, el('a', { class: 'plain', href: channelHref(x.channel_id) }, x.name || x.channel_id), flag);
}
function hiddenRow(row, showChannel) {
  const since = row.hidden_since;
  const first = el('td', {},
    external(watchUrl(row.video_id), el('span', { class: 'video-title' }, row.is_new ? el('span', { class: 'pill' }, 'MỚI') : null, row.title || row.video_id)),
    el('div', { class: 'sub' }, [
      showChannel ? el('a', { class: 'plain', href: channelHref(row.channel_id) }, row.channel_name) : null,
      showChannel ? ' · ' : null,
      `đăng ${ago(utcToVn(row.published_at))}`,
      row.views === null || row.views === undefined ? null : ' · ',
      row.views === null || row.views === undefined ? null : el('a', { href: `#video/${encodeURIComponent(row.video_id)}`, title: 'Lượt xem gần nhất trước khi ẩn. Bấm để xem biểu đồ.' }, views(row.views)),
    ]));
  const windowText = `Bị ẩn trong khoảng ${dt(row.last_seen)} → ${dt(since)}`;
  return el('tr', {}, first,
    el('td', { class: 'c-detail' }, badge(DETAIL[detailOf(row)])),
    el('td', { class: 'nowrap c-time sub', title: windowText }, `Phát hiện ${ago(since)}`));
}
function hiddenTable(rows, showChannel) {
  return el('div', { class: 'table-wrap free' }, el('table', { class: 'fixed' },
    el('tbody', {}, rows.map((r) => hiddenRow(r, showChannel)))));
}

const pages = {
  async overview() {
    const [o, channels, daily] = await Promise.all([api('/api/overview'), api('/api/channels'), api('/api/daily')]);
    const r = o.reconcile;
    const run = o.latest_run;
    const today = daily.days.find((d) => d.day === vnToday()) || { hidden: 0, new: 0 };
    const yesterday = daily.days.find((d) => d.day === shiftDay(vnToday(), -1)) || { hidden: 0, new: 0 };
    const tile = (href, label, value, note) => el(href ? 'a' : 'div', { class: 'tile', href: href || undefined },
      el('div', { class: 'label' }, label), el('div', { class: 'value' }, value), el('div', { class: 'note' }, note));
    const headline = run ? el('section', { class: `headline ${o.new_hidden ? 'alert' : 'calm'}` },
      el('div', {},
        el('div', { class: 'big' }, o.new_hidden ? `${num(o.new_hidden)} video vừa bị ẩn ở ${num(run.channels_hidden)} kênh` : 'Không có video nào vừa bị ẩn'),
        el('p', { class: 'muted small' }, `Đợt quét ${ago(run.started_at)} (${dt(run.started_at)}) · ${num(run.new_count)} video mới · ${num(run.reappeared_count)} xuất hiện lại · ${run.channels_error ? `⚠ ${run.channels_error} kênh lỗi` : `${run.channels_ok} kênh không lỗi`}`)),
      o.new_hidden ? el('a', { class: 'go', href: '#hidden/new' }, 'Xem các video này →') : null)
      : el('section', { class: 'headline' }, el('div', { class: 'big' }, 'Chưa có đợt quét nào'));
    const chartBox = el('div', { class: 'chart' });
    const search = el('input', { type: 'search', placeholder: 'Tìm kênh…', 'aria-label': 'Tìm kênh' });
    const holder = el('div');
    let filter = 'all';
    let mode = 'groups';
    const openGroups = new Set();
    const maxRate = Math.max(0, ...channels.map((c) => c.hidden_rate));
    const cols = [
      { key: 'name', label: 'Kênh', render: channelNameCell },
      { key: 'public_count', label: 'Công khai', num: true },
      { key: 'hidden_count', label: 'Đang ẩn', num: true },
      { key: 'hidden_rate', label: 'Tỉ lệ ẩn', num: true, class: 'hide-sm', render: (x) => rateCell(x, maxRate), help: 'Đang ẩn ÷ (công khai + đang ẩn)' },
      { key: 'new_hidden', label: 'Vừa ẩn', num: true, render: (x) => (x.new_hidden ? el('strong', { class: 'hot' }, num(x.new_hidden)) : el('span', { class: 'dim' }, '–')), help: 'Trong đợt quét gần nhất' },
      { key: 'new_public', label: 'Vừa đăng', num: true, class: 'hide-sm', help: 'Trong đợt quét gần nhất' },
      { key: 'views_24h', label: 'Xem 24 giờ', num: true, class: 'hide-sm', render: (x) => (x.views_24h ? `+${fmtCompact.format(x.views_24h)}` : el('span', { class: 'dim' }, '–')), help: 'Tổng lượt xem của kênh tăng thêm trong 24 giờ qua' },
    ];
    function drawTable() {
      const q = search.value.trim().toLowerCase();
      const rows = channels.filter((c) => (!q || (c.name || '').toLowerCase().includes(q))
        && (filter === 'all' || (filter === 'hidden' && c.hidden_count) || (filter === 'new' && c.new_hidden)));
      if (mode === 'channels' || !rows.length) {
        holder.replaceChildren(dataTable(cols, rows, { rowHref: (x) => channelHref(x.channel_id), empty: 'Không có kênh phù hợp' }));
      } else {
        holder.replaceChildren(groupTable(cols, rows, openGroups, Boolean(q) || filter !== 'all', drawTable));
      }
    }
    search.addEventListener('input', drawTable);
    show(
      headline,
      el('div', { class: 'tiles' },
        tile('#daily', 'Bị ẩn hôm nay', num(today.hidden), `Hôm qua: ${num(yesterday.hidden)}`),
        tile('#hidden', 'Tổng đang ẩn', num(o.hidden), `${fmtPercent.format(o.hidden_rate)} số video đã theo dõi`),
        tile('#published', 'Video mới hôm nay', num(today.new), `Hôm qua: ${num(yesterday.new)}`),
        tile(null, 'Video công khai', num(o.public), `${num(o.channels_active)} kênh đang theo dõi`)),
      el('div', { class: 'two-col' },
        el('section', { class: 'panel' },
          el('div', { class: 'panel-head' },
            el('div', {}, el('h2', {}, 'Video mới và video ẩn theo ngày'), el('p', { class: 'muted small' }, 'Tính theo ngày phát hiện')),
            el('div', { class: 'legend' }, el('span', {}, el('i', { class: 'swatch s1' }), 'Video mới'), el('span', {}, el('i', { class: 'swatch s2' }), 'Video ẩn'))),
          chartBox),
        el('section', { class: 'panel' },
          el('h2', {}, `Trạng thái ${num(o.hidden)} video đang ẩn`),
          el('ul', { class: 'detail-list' }, o.hidden_details.map((d) => el('li', {},
            el('a', { href: `#hidden/${d.detail}` }, badge(DETAIL[d.detail] || DETAIL.UNKNOWN), el('b', {}, num(d.n)))))),
          el('p', { class: 'note-warn', title: 'Có trong tổng video nhập tay nhưng công cụ chưa từng thấy' }, el('b', {}, num(r.unreconciled)), ` video chưa thấy, theo tổng nhập tay của ${r.channels} kênh. Chưa chắc là bị ẩn.`),
          r.warnings.length ? el('p', { class: 'note-warn' }, `⚠ Nên cập nhật tổng nhập tay: ${r.warnings.join(', ')}. `, el('a', { href: '#channels' }, 'Sửa')) : null)),
      el('div', { class: 'section-head toolbar' }, el('h2', {}, 'Các kênh'),
        chips([
          { value: 'groups', label: 'Theo nhóm' },
          { value: 'channels', label: 'Từng kênh' },
        ], mode, (v) => { mode = v; drawTable(); }),
        el('span', { class: 'spacer' }),
        chips([
          { value: 'all', label: 'Tất cả', count: channels.length },
          { value: 'hidden', label: 'Có video ẩn', count: channels.filter((c) => c.hidden_count).length },
          { value: 'new', label: 'Vừa có video ẩn', count: channels.filter((c) => c.new_hidden).length },
        ], filter, (v) => { filter = v; drawTable(); }), search),
      holder,
    );
    drawTable();
    resizeHandler = dailyChart(chartBox, daily.days);
  },

  async hidden(arg) {
    const rows = await api('/api/hidden');
    let filter = arg && (arg === 'new' || DETAIL[arg]) ? arg : 'all';
    let expandAll = false;
    const expandBtn = el('button', { type: 'button', class: 'ghost', onclick: () => {
      expandAll = !expandAll;
      expandBtn.textContent = expandAll ? 'Thu gọn tất cả' : 'Mở tất cả';
      apply();
    } }, 'Mở tất cả');
    const search = el('input', { type: 'search', placeholder: 'Tìm tiêu đề hoặc Video ID…', 'aria-label': 'Tìm video' });
    const names = [...new Set(rows.map((r) => r.channel_name))].sort((a, b) => a.localeCompare(b, 'vi'));
    const channelSel = el('select', { 'aria-label': 'Lọc theo kênh' }, el('option', { value: '' }, 'Tất cả kênh'), names.map((n) => el('option', { value: n }, n)));
    const holder = el('div');
    const options = [
      { value: 'all', label: 'Tất cả', count: rows.length },
      { value: 'new', label: 'Vừa bị ẩn', count: rows.filter((r) => r.is_new).length },
      ...Object.entries(DETAIL).map(([k, v]) => ({ value: k, label: v.label, count: rows.filter((r) => detailOf(r) === k).length })).filter((o) => o.count),
    ];
    function apply() {
      const q = search.value.trim().toLowerCase();
      const out = rows.filter((r) => (!q || (r.title || '').toLowerCase().includes(q) || r.video_id.toLowerCase().includes(q))
        && (!channelSel.value || r.channel_name === channelSel.value)
        && (filter === 'all' || (filter === 'new' ? r.is_new : detailOf(r) === filter)));
      const groups = new Map();
      out.forEach((r) => {
        const day = (r.hidden_since || '').slice(0, 10);
        if (!groups.has(day)) groups.set(day, []);
        groups.get(day).push(r);
      });
      const narrowed = Boolean(q) || Boolean(channelSel.value) || filter !== 'all';
      holder.replaceChildren(...(out.length ? [...groups].map(([day, list]) => {
        const byChannel = new Map();
        list.forEach((r) => {
          if (!byChannel.has(r.channel_id)) byChannel.set(r.channel_id, []);
          byChannel.get(r.channel_id).push(r);
        });
        const channels = [...byChannel.values()].sort((a, b) => b.length - a.length);
        return el('section', {},
          el('div', { class: 'group-title' }, el('h3', {}, day ? dayLabel(day) : 'Không rõ ngày'),
            el('span', { class: 'muted small' }, `${num(list.length)} video ở ${num(channels.length)} kênh`)),
          channels.map((videos) => {
            const fresh = videos.filter((v) => v.is_new).length;
            return el('details', { class: 'fold-channel', open: narrowed || expandAll },
              el('summary', {}, el('span', { class: 'name' }, videos[0].channel_name),
                fresh ? el('span', { class: 'pill' }, `${fresh} MỚI`) : null,
                el('span', { class: 'n' }, `${num(videos.length)} video`)),
              hiddenTable(videos, false));
          }));
      }) : [el('div', { class: 'empty' }, 'Không có video phù hợp')]));
    }
    search.addEventListener('input', apply);
    channelSel.addEventListener('input', apply);
    show(el('div', { class: 'toolbar' }, chips(options, filter, (v) => { filter = v; apply(); }), el('span', { class: 'spacer' }), expandBtn, channelSel, search), holder);
    apply();
  },

  async published(arg) {
    const day = /^\d{4}-\d{2}-\d{2}$/.test(arg || '') ? arg : vnToday();
    const data = await api(`/api/published?date=${encodeURIComponent(day)}`);
    const go = (d) => { location.hash = `#published/${d}`; };
    const input = el('input', { type: 'date', value: day, 'aria-label': 'Chọn ngày', onchange: (e) => e.target.value && go(e.target.value) });
    const posted = data.channels.filter((c) => c.count);
    const idle = data.channels.filter((c) => !c.count);
    const notScanned = idle.filter((c) => c.state === 'NOT_SCANNED').length;
    const errors = idle.filter((c) => c.state === 'ERROR').length;
    const stateNote = [notScanned ? `⚠ ${notScanned} kênh chưa được quét ngày này` : null, errors ? `⚠ ${errors} kênh lỗi quét` : null].filter(Boolean).join(' · ');
    show(
      el('div', { class: 'panel-head' },
        el('div', {}, el('h2', {}, `${data.is_today ? 'Hôm nay, ' : ''}${longDay(day)}`),
          el('p', { class: 'muted small' }, `${num(data.videos.length)} video từ ${posted.length}/${data.channels.length} kênh, giờ Việt Nam`)),
        el('div', { class: 'date-nav' },
          el('button', { type: 'button', onclick: () => go(shiftDay(day, -1)) }, '← Hôm trước'), input,
          el('button', { type: 'button', disabled: day >= vnToday(), onclick: () => go(shiftDay(day, 1)) }, 'Hôm sau →'),
          data.is_today ? null : el('button', { type: 'button', onclick: () => go(vnToday()) }, 'Hôm nay'))),
      stateNote ? el('p', { class: 'note-warn' }, stateNote) : null,
      data.videos.length
        ? el('div', {},
          el('div', { class: 'posted-row' }, posted.slice(0, 12).map((c) => el('a', { class: 'plain', href: channelHref(c.channel_id) }, `${c.name} (${c.count})`)), posted.length > 12 ? `+${posted.length - 12} kênh` : null),
          el('div', { class: 'video-grid' }, data.videos.map((v) => videoCard(v))))
        : el('div', { class: 'panel empty' }, 'Chưa ghi nhận video nào trong ngày này.', el('br'),
          el('button', { type: 'button', class: 'go', onclick: () => go(shiftDay(day, -1)) }, '← Xem ngày trước')),
      idle.length ? el('details', { class: 'fold' },
        el('summary', {}, `${idle.length} kênh không có video trong ngày này`),
        el('ul', { class: 'chan-list' }, idle.map((c) => el('li', {}, el('a', { class: 'plain', href: channelHref(c.channel_id) }, c.name))))) : null,
    );
  },

  async daily() {
    const data = await api('/api/daily');
    const days = data.days.slice(0, 14);
    const baseline = data.days.reduce((s, d) => s + d.baseline, 0);
    let metric = 'hidden';
    let showAll = false;
    const holder = el('div');
    const toggle = el('label', { class: 'small' }, el('input', { type: 'checkbox', onchange: (e) => { showAll = e.target.checked; draw(); } }), ' Hiện cả kênh không có số liệu');
    function draw() {
      const value = (c, d) => (c.days[d.day] ? c.days[d.day][metric] : 0);
      const rows = data.channels.filter((c) => showAll || c[metric]).sort((a, b) => b[metric] - a[metric] || (a.name || '').localeCompare(b.name || '', 'vi'));
      const max = Math.max(1, ...rows.flatMap((c) => days.map((d) => value(c, d))));
      const heat = (v) => el('td', { class: `cell${v ? ` q${Math.min(4, Math.ceil((v / max) * 4))}` : ''}` }, v || '');
      holder.replaceChildren(rows.length ? el('div', { class: 'table-wrap' }, el('table', { class: 'heat' },
        el('thead', {}, el('tr', {},
          el('th', { class: 'name', scope: 'col' }, 'Kênh'), el('th', { class: 'total', scope: 'col' }, 'Tổng'),
          days.map((d) => el('th', { class: 'cell', scope: 'col' }, shortDay(d.day))))),
        el('tbody', {},
          el('tr', { class: 'sum' }, el('td', { class: 'name' }, 'Tất cả kênh'),
            el('td', { class: 'total' }, num(data.days.reduce((s, d) => s + d[metric], 0))),
            days.map((d) => el('td', { class: 'cell' }, d[metric] || ''))),
          rows.map((c) => el('tr', {},
            el('td', { class: 'name', title: c.name }, el('a', { class: 'plain', href: channelHref(c.channel_id) }, c.name)),
            el('td', { class: 'total' }, num(c[metric])),
            days.map((d) => heat(value(c, d))))))))
        : el('div', { class: 'panel empty' }, 'Chưa có kênh nào có số liệu này.'));
    }
    show(
      el('div', { class: 'toolbar' },
        chips([
          { value: 'hidden', label: 'Video ẩn', count: data.days.reduce((s, d) => s + d.hidden, 0) },
          { value: 'new', label: 'Video mới', count: data.days.reduce((s, d) => s + d.new, 0) },
          { value: 'reappeared', label: 'Xuất hiện lại', count: data.days.reduce((s, d) => s + d.reappeared, 0) },
        ], metric, (v) => { metric = v; draw(); }),
        toggle, el('span', { class: 'spacer' }),
        el('span', { class: 'scale', 'aria-label': 'Thang màu: càng đậm càng nhiều' }, 'Ít', el('i', { class: 'q1' }), el('i', { class: 'q2' }), el('i', { class: 'q3' }), el('i', { class: 'q4' }), 'Nhiều')),
      holder,
      baseline ? el('p', { class: 'muted small section-head' }, `Không tính ${num(baseline)} video đăng đã lâu, chỉ mới được ghi nhận lần đầu.`) : null);
    draw();
  },

  async channels() {
    const error = el('p', { class: 'error', role: 'alert', hidden: true });
    const showError = (err) => { error.textContent = err.message; error.hidden = false; };
    const input = el('input', { placeholder: 'Channel ID (UC...), URL kênh hoặc @handle', 'aria-label': 'Kênh cần thêm', required: true });
    const search = el('input', { type: 'search', placeholder: 'Tìm kênh…', 'aria-label': 'Tìm kênh' });
    const holder = el('div');
    let rows = [];
    let readOnly = false;
    async function load() { rows = await api('/api/channels?all=1'); draw(); }
    async function patch(id, body) { try { error.hidden = true; await send(`/api/channels/${id}`, 'PATCH', body); await load(); } catch (err) { showError(err); } }
    const form = el('form', {
      class: 'add-form',
      onsubmit: async (e) => {
        e.preventDefault();
        try { error.hidden = true; await send('/api/channels', 'POST', { input: input.value }); input.value = ''; await load(); } catch (err) { showError(err); }
      },
    }, input, el('button', { class: 'primary', type: 'submit' }, 'Thêm kênh'));
    function draw() {
      const q = search.value.trim().toLowerCase();
      const out = rows.filter((r) => !q || (r.name || '').toLowerCase().includes(q) || r.channel_id.toLowerCase().includes(q))
        .sort((a, b) => b.active - a.active || (a.name || '').localeCompare(b.name || '', 'vi'));
      holder.replaceChildren(dataTable([
        { key: 'name', label: 'Kênh', render: (x) => el('div', {}, el('a', { class: 'plain', href: channelHref(x.channel_id) }, x.name || x.channel_id), el('div', { class: 'sub hide-sm' }, x.channel_id)) },
        { key: 'active', label: 'Theo dõi', render: (x) => el('input', { class: 'switch', type: 'checkbox', checked: x.active, ...(readOnly ? { disabled: true } : {}), 'aria-label': `Theo dõi ${x.name}`, onchange: (e) => patch(x.channel_id, { active: e.target.checked }) }) },
        {
          key: 'manual_total', label: 'Tổng nhập tay', num: true, help: 'Sửa số này để tính lại tổng video từ thời điểm hiện tại',
          render: (x) => el('input', {
            class: 'manual', type: 'number', min: 0, step: 1, value: x.manual_total ?? '', ...(readOnly ? { disabled: true } : {}), 'aria-label': `Tổng video của ${x.name}`,
            onchange: (e) => patch(x.channel_id, { manual_total: e.target.value === '' ? null : Number(e.target.value) }),
          }),
        },
        { key: 'total', label: 'Tổng hiện tại', num: true, render: (x) => (x.total_warning ? el('span', { title: 'Thấp hơn số video đã theo dõi: nên cập nhật' }, `⚠ ${num(x.total)}`) : num(x.total)) },
        { key: 'last_scan_at', label: 'Quét lần cuối', class: 'nowrap hide-sm', render: (x) => timeAgo(x.last_scan_at) },
        { key: 'last_scan_status', label: 'Trạng thái', render: scanState },
      ], out, { empty: 'Không có kênh phù hợp' }));
    }
    search.addEventListener('input', draw);
    const settings = await api('/api/settings');
    readOnly = Boolean(settings.static);
    const notifyResult = el('span', { class: 'muted small', role: 'status' });
    const toggleRow = (key, label) => el('label', { class: 'setting' },
      el('input', { class: 'switch', type: 'checkbox', checked: settings[key], onchange: (e) => send('/api/settings', 'PATCH', { [key]: e.target.checked }).catch(showError) }), label);
    const systemPanel = settings.static ? el('section', { class: 'panel' },
      el('h2', {}, 'Bản online chỉ để xem'),
      el('p', { class: 'muted small' }, 'GitHub Actions tự quét mỗi giờ. Khi có video bị ẩn, xuất hiện lại hoặc kênh quét lỗi, GitHub sẽ gửi thông báo về tài khoản của bạn. Muốn thêm, bớt kênh hoặc sửa số nhập tay thì cần cập nhật dữ liệu từ máy.')) : el('section', { class: 'panel' },
      el('h2', {}, 'Thông báo và chạy nền'),
      settings.can_notify ? el('div', { class: 'settings' },
        toggleRow('notify_hidden', 'Báo khi có video bị ẩn hoặc xuất hiện lại'),
        toggleRow('notify_new', 'Báo khi có video mới (có thể nhiều mỗi ngày)'),
        toggleRow('notify_errors', 'Báo khi kênh bắt đầu quét lỗi')) : el('p', { class: 'muted small' }, settings.hosted ? 'Chưa cấu hình Telegram (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID).' : 'Thông báo máy tính chỉ hỗ trợ Windows.'),
      el('div', { class: 'toolbar section-note' },
        settings.can_notify ? el('button', {
          type: 'button',
          onclick: async () => {
            notifyResult.textContent = 'Đang gửi…';
            try { await send('/api/notify-test', 'POST'); notifyResult.textContent = settings.hosted ? 'Đã gửi, hãy kiểm tra Telegram.' : 'Đã gửi. Nếu không thấy, hãy kiểm tra Do Not Disturb trong cài đặt Windows.'; } catch (err) { notifyResult.textContent = `Chưa gửi được: ${err.message}`; }
          },
        }, 'Gửi thử thông báo') : null, notifyResult),
      settings.hosted ? null : el('p', { class: 'muted small' }, settings.autostart
        ? 'Tự chạy khi đăng nhập Windows: đang bật.'
        : 'Tự chạy khi đăng nhập Windows: đang tắt. Bật bằng lệnh python -m monitor.service install.'));
    show(
      systemPanel,
      settings.static ? null : el('section', { class: 'panel' }, el('h2', {}, 'Thêm kênh'), form, error,
        el('p', { class: 'muted small section-note' }, 'Lần quét đầu của kênh mới chỉ ghi nhận video đang có, không tính là video mới.')),
      el('div', { class: 'toolbar' }, el('h2', {}, 'Danh sách kênh'), el('span', { class: 'spacer' }), search),
      holder);
    await load();
  },

  async runs() {
    const rows = await api('/api/runs');
    const logs = el('div', { class: 'section-head' });
    let onlyChanges = false;
    const holder = el('div');
    async function open(run) {
      const data = await api(`/api/run-logs?run_id=${encodeURIComponent(run.run_id)}`);
      logs.replaceChildren(el('h2', {}, `Nhật ký đợt ${dt(run.started_at)}`), el('div', { class: 'section-head' }, dataTable([
        { key: 'at', label: 'Thời điểm', class: 'nowrap', render: (x) => hm(x.at) },
        { key: 'channel_name', label: 'Kênh' },
        { key: 'result', label: 'Kết quả' },
        { key: 'detail', label: 'Chi tiết' },
      ], data, { empty: 'Sheet cũ không lưu nhật ký từng kênh cho đợt này' })));
      logs.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
    function draw() {
      const out = rows.filter((r) => !onlyChanges || r.new_count || r.hidden_count || r.reappeared_count || r.channels_error);
      holder.replaceChildren(dataTable([
        { key: 'started_at', label: 'Bắt đầu', class: 'nowrap', render: (x) => dt(x.started_at) },
        { key: 'trigger', label: 'Nguồn', class: 'hide-sm', render: (x) => ({ sheet: 'Sheet cũ', manual: 'Thủ công', schedule: 'Theo lịch' }[x.trigger] || '–') },
        { key: 'channels_ok', label: 'Kênh OK', num: true },
        { key: 'channels_error', label: 'Kênh lỗi', num: true, render: (x) => (x.channels_error ? `⚠ ${x.channels_error}` : el('span', { class: 'dim' }, '–')) },
        { key: 'new_count', label: 'Video mới', num: true },
        { key: 'hidden_count', label: 'Video ẩn', num: true },
        { key: 'reappeared_count', label: 'Xuất hiện lại', num: true },
        { key: 'note', label: 'Ghi chú', class: 'hide-sm', render: (x) => x.note || '' },
        { key: '', label: '', render: (x) => el('button', { type: 'button', class: 'link', onclick: () => open(x) }, 'Nhật ký') },
      ], out));
    }
    show(
      el('div', { class: 'toolbar' }, chips([
        { value: 'all', label: 'Tất cả', count: rows.length },
        { value: 'changes', label: 'Có thay đổi', count: rows.filter((r) => r.new_count || r.hidden_count || r.reappeared_count || r.channels_error).length },
      ], 'all', (v) => { onlyChanges = v === 'changes'; draw(); })),
      holder, logs);
    draw();
  },

  async channel(arg) {
    const data = await api(`/api/channel?id=${encodeURIComponent(arg || '')}`);
    const c = data.channel;
    const tile = (label, value, note) => el('div', { class: 'tile' }, el('div', { class: 'label' }, label), el('div', { class: 'value' }, value), el('div', { class: 'note' }, note));
    const chartBox = el('div', { class: 'chart' });
    show(
      el('a', { class: 'back', href: '#overview' }, '← Tổng quan'),
      el('div', { class: 'panel-head' },
        el('div', {}, el('h2', {}, c.name || c.channel_id),
          el('p', { class: 'muted small' }, scanState(c), ` · Quét ${ago(c.last_scan_at)}`, c.last_error ? ` · ${c.last_error}` : '')),
        external(`https://www.youtube.com/channel/${encodeURIComponent(c.channel_id)}`, 'Mở trên YouTube ↗')),
      el('div', { class: 'tiles' },
        tile('Video công khai', num(c.public_count), c.total === null ? 'Chưa có tổng nhập tay' : `Tổng nhập tay hiện tại: ${num(c.total)}`),
        tile('Đang ẩn', num(c.hidden_count), `${fmtPercent.format(c.hidden_rate)} số video đã theo dõi`),
        tile('Người đăng ký', num(c.subscribers), c.stats_at ? `Cập nhật ${ago(c.stats_at)}` : 'Chưa có dữ liệu'),
        tile('Tổng lượt xem', c.total_views === null ? '–' : fmtCompact.format(c.total_views), c.views_24h ? `+${fmtCompact.format(c.views_24h)} trong 24 giờ` : 'Chưa đủ 24 giờ dữ liệu'),
        tile('Video chưa thấy', num(c.unreconciled), c.total_warning ? '⚠ Tổng nhập tay đang thấp hơn số đã theo dõi' : 'Theo tổng nhập tay, chưa chắc bị ẩn')),
      el('section', { class: 'panel' }, el('div', { class: 'panel-head' }, el('h2', {}, 'Tổng lượt xem của kênh theo thời gian')), chartBox),
      data.growing.length ? el('div', { class: 'group-title' }, el('h3', {}, 'Tăng lượt xem nhanh nhất'), el('span', { class: 'muted small' }, 'Trong 24 giờ qua')) : null,
      data.growing.length ? dataTable([
        { key: 'title', label: 'Video', render: (x) => el('a', { class: 'plain', href: `#video/${encodeURIComponent(x.video_id)}` }, x.title || x.video_id) },
        { key: 'growth', label: 'Tăng thêm', num: true, render: (x) => `+${num(x.growth)}` },
        { key: 'views', label: 'Tổng lượt xem', num: true },
      ], data.growing) : null,
      el('div', { class: 'group-title' }, el('h3', {}, 'Video đang ẩn'), el('span', { class: 'muted small' }, `${num(data.hidden.length)} video`)),
      data.hidden.length ? hiddenTable(data.hidden, false) : el('div', { class: 'panel empty' }, 'Kênh này không có video bị ẩn.'),
      el('div', { class: 'group-title' }, el('h3', {}, 'Video đăng gần đây'), el('span', { class: 'muted small' }, `${num(data.recent.length)} video mới nhất đang công khai`)),
      data.recent.length ? el('div', { class: 'video-grid' }, data.recent.map((v) => videoCard(v, { channel: false }))) : el('div', { class: 'panel empty' }, 'Chưa có video.'),
    );
    resizeHandler = lineChart(chartBox, data.history.map((h) => ({ at: h.at, value: h.total_views })), 'Tổng lượt xem');
  },

  async video(arg) {
    const data = await api(`/api/video?id=${encodeURIComponent(arg || '')}`);
    const v = data.video;
    const tile = (label, value, note) => el('div', { class: 'tile' }, el('div', { class: 'label' }, label), el('div', { class: 'value' }, value), el('div', { class: 'note' }, note));
    const chartBox = el('div', { class: 'chart' });
    const stats = v.stats_at ? `Cập nhật ${ago(v.stats_at)}` : 'Chưa có dữ liệu';
    show(
      el('a', { class: 'back', href: channelHref(v.channel_id) }, `← ${v.channel_name}`),
      el('div', { class: 'panel-head' },
        el('div', {}, el('h2', {}, v.title || v.video_id),
          el('p', { class: 'muted small' }, `Đăng ${dt(utcToVn(v.published_at))} · `, v.status === 'IN_UPLOADS' ? 'Đang công khai' : `${DETAIL[detailOf(v)].label}, phát hiện ${ago(v.hidden_since)}`)),
        external(watchUrl(v.video_id), 'Mở trên YouTube ↗')),
      el('div', { class: 'tiles' },
        tile(v.status === 'IN_UPLOADS' ? 'Lượt xem' : 'Lượt xem trước khi ẩn', num(v.views), stats),
        tile('Lượt thích', num(v.likes), stats),
        tile('Bình luận', num(v.comments), stats)),
      el('section', { class: 'panel' }, el('div', { class: 'panel-head' }, el('h2', {}, 'Lượt xem theo thời gian')), chartBox));
    resizeHandler = lineChart(chartBox, data.history.map((h) => ({ at: h.at, value: h.views })), 'Lượt xem');
  },
};

let resizeHandler = null;
let wasScanning = false;
let hasApiKey = true;
let helpMessage = null;

async function render() {
  const [name, ...rest] = location.hash.slice(1).split('/');
  const page = pages[name] ? name : 'overview';
  const arg = rest.length ? decodeURIComponent(rest.join('/')) : undefined;
  resizeHandler = null;
  hideTip();
  document.querySelectorAll('.tabs a').forEach((a) => {
    const on = a.dataset.tab === page || (['channel', 'video'].includes(page) && a.dataset.tab === 'overview');
    if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  try {
    await pages[page](arg);
    window.scrollTo(0, 0);
  } catch (err) {
    show(el('p', { class: 'error', role: 'alert' }, `Không tải được dữ liệu: ${err.message}`));
  }
}

let cachedOverview = null;
let cachedRunId;
let pollSeconds = 5;

async function refreshStatus() {
  let status;
  try { status = await api('/api/status'); } catch (err) { scanSummary.textContent = `Mất kết nối máy chủ: ${err.message}`; return; }
  hasApiKey = status.has_api_key;
  pollSeconds = status.poll_seconds || pollSeconds;
  scanBtn.hidden = Boolean(status.static);
  scanBtn.disabled = status.scanning;
  scanBtn.textContent = status.scanning ? 'Đang quét…' : 'Quét ngay';
  scanBtn.title = status.has_api_key ? '' : 'Cần YOUTUBE_API_KEY trong file .env';
  const parts = [];
  if (helpMessage) parts.push(helpMessage);
  if (status.last_error) parts.push(`Đợt quét trước gặp lỗi: ${status.last_error}`);
  banner.textContent = parts.join(' ');
  banner.hidden = !parts.length;
  // Tổng quan chỉ đổi khi có đợt quét mới: không tính lại ở mỗi lượt hỏi trạng thái.
  if (!cachedOverview || cachedRunId !== status.latest_run_id) {
    // Bản online không có trạng thái "đang quét": dữ liệu mới thì vẽ lại luôn.
    const newData = status.static && cachedOverview;
    cachedOverview = await api('/api/overview').catch(() => null);
    cachedRunId = status.latest_run_id;
    if (newData) render();
  }
  const overview = cachedOverview;
  if (!overview) return;
  const run = overview.latest_run;
  hiddenCount.textContent = overview.new_hidden;
  hiddenCount.hidden = !overview.new_hidden;
  hiddenCount.title = 'Video vừa bị ẩn trong đợt quét gần nhất';
  const pieces = [];
  if (status.scanning) pieces.push('Đang quét…');
  else if (run) pieces.push(`Cập nhật ${ago(run.started_at)}`);
  else pieces.push('Chưa có đợt quét');
  if (!status.has_api_key) pieces.push('chưa bật quét vì thiếu khoá API');
  if (status.next_scan && !status.scanning) pieces.push(`lần tới ${new Date(status.next_scan * 1000).toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Ho_Chi_Minh' })}`);
  const stale = run && !status.scanning && hoursSince(run.started_at) >= STALE_HOURS;
  scanSummary.replaceChildren(pieces.join(' · '), stale ? el('span', { class: 'stale' }, ' · ⚠ Dữ liệu đã cũ') : '');
  if (wasScanning && !status.scanning) render();
  wasScanning = status.scanning;
}

/* Giao diện sáng/tối: nhớ lựa chọn, mặc định theo hệ thống. */
function currentTheme() {
  return document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
}
function applyTheme(theme) {
  if (theme) document.documentElement.dataset.theme = theme;
  const dark = currentTheme() === 'dark';
  themeBtn.textContent = dark ? '☀ Giao diện sáng' : '☾ Giao diện tối';
}
themeBtn.addEventListener('click', () => {
  const next = currentTheme() === 'dark' ? 'light' : 'dark';
  try { localStorage.setItem('theme', next); } catch (err) { /* Trình duyệt chặn lưu trữ: vẫn đổi trong phiên này. */ }
  applyTheme(next);
});
let savedTheme = null;
try { savedTheme = localStorage.getItem('theme'); } catch (err) { /* Bỏ qua. */ }
applyTheme(savedTheme);

function applySize(size) {
  document.documentElement.dataset.size = size;
  sizeBtn.textContent = size === 'large' ? 'Chữ thường' : 'Chữ lớn';
  sizeBtn.setAttribute('aria-pressed', String(size === 'large'));
  if (resizeHandler) resizeHandler();
}
sizeBtn.addEventListener('click', () => {
  const next = document.documentElement.dataset.size === 'large' ? 'normal' : 'large';
  try { localStorage.setItem('size', next); } catch (err) { /* Vẫn đổi trong phiên này. */ }
  applySize(next);
});
let savedSize = 'normal';
try { savedSize = localStorage.getItem('size') || 'normal'; } catch (err) { /* Bỏ qua. */ }
applySize(savedSize);

scanBtn.addEventListener('click', async () => {
  helpMessage = null;
  if (!hasApiKey) {
    helpMessage = 'Chưa quét được: hãy thêm YOUTUBE_API_KEY vào file .env rồi khởi động lại server. Trong lúc đó bạn vẫn xem được dữ liệu đã lưu.';
  } else {
    try {
      const result = await send('/api/scan', 'POST');
      if (result && result.queued) helpMessage = 'Đã yêu cầu quét. Đợt quét thường bắt đầu sau khoảng một phút.';
      else wasScanning = true;
    } catch (err) {
      helpMessage = err.message;
    }
  }
  refreshStatus();
});
window.addEventListener('hashchange', () => { helpMessage = null; banner.hidden = true; refreshStatus(); render(); });
window.addEventListener('resize', () => { if (resizeHandler) resizeHandler(); });
// Tab đang ẩn thì không hỏi: để quên một tab không được làm tốn hạn mức CSDL.
async function pollStatus() {
  if (!document.hidden) await refreshStatus();
  setTimeout(pollStatus, pollSeconds * 1000);
}
pollStatus();
render();
