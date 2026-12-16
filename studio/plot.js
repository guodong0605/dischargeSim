import { numericValue } from './numbers.js'
// 绘图只读 API 响应，所有磁通、涡流单元电流和边界都由计算层提供。
export const blue = '#1458e6',
  green = '#008c82',
  orange = '#e47725',
  ink = '#223954',
  purple = '#8952cc'
export const esc = (x) =>
  String(x).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;')
export const fmt = (x, n = 3) => (x == null || !Number.isFinite(x) ? '—' : Number(x.toFixed(n)).toString())
const text = (x, y, s, anchor = 'middle', color = '#57718c', size = 12) =>
  `<text x="${x}" y="${y}" font-size="${size}" text-anchor="${anchor}" fill="${color}">${esc(s)}</text>`
const line = (x, y, a, b, color = '#dbe4ef', w = 1) =>
  `<line x1="${x}" y1="${y}" x2="${a}" y2="${b}" stroke="${color}" stroke-width="${w}"/>`
const dot = (x, y, r, c, title = '') =>
  `<circle cx="${x}" cy="${y}" r="${r}" fill="${c}"><title>${esc(title)}</title></circle>`
export function legend(items, interactive = false) {
  const entries = items.map(([name, color, id, style]) => {
    const icon = `<i class="${style || ''}" style="--swatch:${color}"></i>`
    if (interactive && id)
      return `<button type="button" data-curve="${id}" aria-pressed="true" title="显示或隐藏${esc(name)}">${icon}${esc(name)}</button>`
    return `<span>${icon}${esc(name)}</span>`
  })
  return '<div class="legend">' + entries.join('') + '</div>'
}

// 图例只改变 SVG 可见性。状态随面板存放，不写入物理参数，换帧和回放结束时恢复。
export function bindLayers(host, task) {
  const center = host.closest('#center') || host
  center.hiddenCurves ??= {}
  const hidden = (center.hiddenCurves[task] ??= new Set())
  for (const button of host.querySelectorAll('button[data-curve]')) {
    const id = button.dataset.curve
    const group = host.querySelectorAll(`[data-layer="${id}"]`)
    function apply() {
      button.setAttribute('aria-pressed', String(!hidden.has(id)))
      for (const item of group) item.style.display = hidden.has(id) ? 'none' : ''
    }
    button.onclick = () => {
      if (hidden.has(id)) hidden.delete(id)
      else hidden.add(id)
      apply()
    }
    apply()
  }
}
function shape(X, Y) {
  return (pts, color, width = 1, fill = 'none', close = false, attr = '') =>
    `<path d="M${pts.map(([r, z]) => fmt(X(r), 2) + ' ' + fmt(Y(z), 2)).join('L')}${close ? 'Z' : ''}" fill="${fill}" stroke="${color}" stroke-width="${width}" stroke-linejoin="round" ${attr}/>`
}
// 求解器使用完整的闭合包络。绘图时只跳过装置表指定的缺口边，不把两块靶板连起来。
// limiter_gap_after 中的 i 表示省略顶点 i 到 i+1 的线段，索引从 0 开始。
export function limiterPaths(machine) {
  const points = machine.limiter
  const gaps = new Set(machine.limiter_gap_after)
  const paths = []
  let part = [points[0]]
  const closed = points[0].every((v, j) => v === points.at(-1)[j])
  for (let i = 0; i < (closed ? points.length - 1 : points.length); i++) {
    if (gaps.has(i)) {
      if (part.length > 1) paths.push(part)
      part = []
    }
    part.push(points[(i + 1) % points.length])
  }
  if (part.length > 1) paths.push(part)
  return paths
}
// 颜色仅用于显示。涡流单元的材料由后端根据装置表与各段中心坐标确定。
export function wallColor(name) {
  return { 'Inconel 625': '#8793a2', SS316: '#93d3ff' }[name] || '#c3ae8a'
}

// 坐标轴各自包含两端，完整绘制包围矩形，墙外的四角同样有场点。
// 每行复用一条散点路径，避免为 128 × 128 个点逐一创建 DOM 元素。
function fieldGrid(p, X, Y) {
  const [xmin, xmax, zmin, zmax] = p.bounds
  const [nx, nz] = p.grid
  const width = X(xmax) - X(xmin)
  const height = Y(zmin) - Y(zmax)
  const diameter = Math.min(2.5, 0.6 * Math.min(width / (nx - 1), height / (nz - 1)))
  const row = p.x_m.map((x) => `M${X(x)} 0h0`).join(' ')
  return `<g data-field-grid="${nx}x${nz}" pointer-events="none">
    <rect x="${X(xmin)}" y="${Y(zmax)}" width="${width}" height="${height}" stroke="#6e99d4" stroke-dasharray="4 3" stroke-width="0.85" fill="#f5faff" fill-opacity=".55" />
    <defs><path id="meshRow" d="${row}" stroke="#5485c3" stroke-width="${diameter}" stroke-linecap="round" opacity=".62"/></defs>
    ${p.z_m.map((z) => `<use href="#meshRow" y="${Y(z)}"/>`).join('')}
  </g>`
}

function diagnosticShapes(d, p, q, path, X, Y) {
  // 同一测站可能同时装有两类探针。用半透明轮廓叠加，选中项最后画。
  const items = d.probes.filter((item) => q.show[item.group])
  items.sort((a, b) => Number(a.name === q.probe) - Number(b.name === q.probe))
  let s = ''
  for (const item of items) {
    const { name, group, width, height, theta_deg } = item
    const color = group === 'MPT' ? green : purple
    const active = q.probe === name
    const polygon = p.probeOutlines[name]
    const tip = `${name} · ${fmt(width * 1000)} × ${fmt(height * 1000)} mm · ${fmt(theta_deg)}°`
    s += `<g data-probe="${esc(name)}" data-group="${esc(group)}"><title>${esc(tip)}</title>`
    s += path(polygon, active ? blue : color, active ? 1.4 : 0.68, color, true, 'fill-opacity=".42"')
    if (active)
      s += `<circle cx="${X(item.r)}" cy="${Y(item.z)}" r="7.5" fill="none" stroke="${blue}" stroke-width="1" stroke-dasharray="2 1"/>`
    s += '</g>'
  }
  if (q.show.FLUX) for (const item of d.loops) s += dot(X(item.r), Y(item.z), 1.65, orange, item.name)
  return s
}

export function zoom(outline, pts, color = blue) {
  const x = outline.map((p) => p[0]),
    y = outline.map((p) => p[1]),
    mx = Math.min(...x),
    my = Math.min(...y)
  const dx = Math.max(...x) - mx,
    dy = Math.max(...y) - my,
    scale = Math.min(180 / dx, 134 / dy)
  const X = (r) => 100 + (r - mx - dx / 2) * scale,
    Y = (z) => 77 - (z - my - dy / 2) * scale
  return `<svg class="zoom" viewBox="0 0 200 154">${shape(X, Y)(outline, color, 1.25, color, true, 'fill-opacity=".08"')}${pts.map(([r, z]) => dot(X(r), Y(z), Math.min(2.6, Math.max(0.42, (Math.min(dx, dy) * scale) / Math.sqrt(pts.length) / 3)), ink, fmt(r, 5) + ', ' + fmt(z, 5))).join('')}</svg>`
}
function tone(t) {
  const base = [248, 250, 249],
    rgb = t < 0 ? [23, 96, 174] : [195, 54, 25]
  return 'rgb(' + base.map((v, j) => Math.round(v + (rgb[j] - v) * Math.abs(t) ** 0.82)).join(',') + ')'
}
function scaleBar(levels, unit) {
  if (levels.length === 1) return `<div class="scale">${unit}　0</div>`
  const v = [0, 5, 10, 15, 20].map((i) => Number(levels[i].toPrecision(3)))
  return `<div class="scale"><b>${esc(unit)}</b><div><div class="tones">${levels
    .slice(1)
    .map((_, i) => `<i style="background:${tone((i + 0.5) / 10 - 1)}"></i>`)
    .join('')}</div><div class="ticks">${v.map((n) => `<span>${n}</span>`).join('')}</div></div></div>`
}
// 零场图按后端返回的实际分级绘制。全图的弱场区较密，局部图按实际范围分级。
const componentName = (name) => (name === 'Bp' ? '|Bp|' : name)
const tickG = (x) => (Math.abs(x) < 1e-12 ? '0' : Number(x.toPrecision(3)).toString())
function bandColor(levels, i, component) {
  const n = levels.length - 1
  const zero = levels.findIndex((v) => Math.abs(v) < 1e-14)
  if (component !== 'Bp') {
    if (zero < 1 || zero === n)
      return tone(
        (levels.at(-1) <= 0 ? -1 : 1) *
          (0.08 + 0.88 * (levels.at(-1) <= 0 ? 1 - (i + 0.5) / n : (i + 0.5) / n)),
      )
    return tone((i + 0.5 - zero) / (i < zero ? zero : n - zero))
  }
  // |Bp| 始终非负，改用由浅到深的单向色阶。
  const ramp = [
    [248, 252, 248],
    [175, 226, 211],
    [70, 176, 178],
    [32, 113, 158],
    [34, 52, 110],
  ]
  const f = ((i + 0.5) / n) * 4,
    j = Math.floor(f)
  return 'rgb(' + ramp[j].map((v, k) => Math.round(v + (ramp[j + 1][k] - v) * (f - j))).join(',') + ')'
}
function nullBar(data, component) {
  const v = data.levels,
    n = v.length - 1
  if (!n) return scaleBar(v, componentName(component) + ' / G')
  const ids = [0, 1, 2, 3, 4].map((i) => Math.round((i * n) / 4))
  // 局部图的正负范围通常不对称，零点要落在真实的颜色分界处。
  const zero = v.indexOf(0)
  if (zero > n * 0.125 && zero < n * 0.875) ids[Math.round((4 * zero) / n)] = zero
  const ticks = [...new Set(ids)]
    .map((i) => `<span style="left:${(100 * i) / n}%">${tickG(v[i])}</span>`)
    .join('')
  const ramp = v
    .slice(1)
    .map(
      (_, i) =>
        `<i style="background:${bandColor(v, i, component)}" title="${tickG(v[i])} 至 ${tickG(v[i + 1])} G"></i>`,
    )
    .join('')
  return `<div class="scale null-scale"><b>${componentName(component)} / G</b><div><div class="tones">${ramp}</div><div class="ticks">${ticks}</div></div></div>`
}

// 全室色标和目标区放大图的范围独立。|Bp| 始终为非负值。
export function rangeForm(component, data) {
  const first = data.levels[0],
    last = data.levels.at(-1)
  return `<form id="rangeForm"><span>色标范围 · G</span>
    <input aria-label="色标下限" type="number" step="any" required ${numericValue(first)} ${component === 'Bp' ? 'min="0"' : ''}>
    <span>至</span><input aria-label="色标上限" type="number" step="any" required ${numericValue(last)}>
    <button type="submit">应用</button><button type="button" id="rangeReset" class="link">默认</button></form>`
}

function fieldBands(data, X, Y, component, detail = false) {
  const { regions, levels, isolines } = data
  const curve = (pts) => 'M' + pts.map(([r, z]) => X(r).toFixed(2) + ' ' + Y(z).toFixed(2)).join('L')
  let s = ''
  regions.forEach((rings, i) => {
    if (!rings.length) return
    const color = isolines ? bandColor(levels, i, component) : tone((i + 0.5) / 10 - 1)
    s += `<path d="${rings.map((p) => curve(p) + 'Z').join('')}" fill-rule="evenodd" fill="${color}" stroke="${isolines ? color : '#364d6060'}" stroke-width=".58"><title>${tickG(levels[i])} 至 ${tickG(levels[i + 1])} G</title></path>`
  })
  if (!isolines) return s
  const placed = []
  let labels = ''
  // 在真实等值线的采样点中挑一个空位放数值，优先标零线。避开图框及已有数字。
  for (const { value, paths } of [...isolines].sort((a, b) => Math.abs(a.value) - Math.abs(b.value))) {
    if (!paths.length) continue
    const zero = value === 0
    const width = zero ? 1.45 : detail ? 0.95 : 0.55
    s += `<path data-level="${value}" d="${paths.map(curve).join('')}" stroke="${zero ? '#163a66' : '#21465f'}" stroke-opacity="${zero ? 1 : detail ? 0.73 : 0.58}" stroke-width="${width}" fill="none"><title>${tickG(value)} G</title></path>`
    if (!detail) continue
    const [left, right, low, high] = data.bounds
    const name = tickG(value)
    const pad = 5 + name.length * 3.6
    let best
    for (const pts of paths) {
      if (pts.length < 4) continue
      for (const [r, z] of pts) {
        const x = X(r),
          y = Y(z)
        if (x - X(left) < pad || X(right) - x < pad || y - Y(high) < 10 || Y(low) - y < 10) continue
        if (placed.some((p) => Math.abs(p.x - x) < pad + p.pad + 5 && Math.abs(p.y - y) < 19)) continue
        const distance = Math.min(95, ...placed.map((p) => Math.hypot(p.x - x, p.y - y)))
        const score = distance - 0.18 * Math.hypot(x - 215, y - 142)
        if (!best || best.score < score) best = { x, y, score, pad }
      }
    }
    if (best) {
      placed.push(best)
      labels += `<text class="contour-value" x="${best.x}" y="${best.y + 4}" fill="#112d48" text-anchor="middle">${name}</text>`
    }
  }
  return s + labels
}

export function coreView(map, component) {
  if (!map?.detail) return ''
  const detail = map.detail,
    [left, right, low, high] = detail.bounds
  const scale = Math.min(324 / (right - left), 249 / (high - low))
  const X = (r) => 220 + (r - (left + right) / 2) * scale,
    Y = (z) => 141 - (z - (low + high) / 2) * scale
  let plot = fieldBands(detail, X, Y, component, true)
  plot += `<rect x="${X(left)}" y="${Y(high)}" width="${(right - left) * scale}" height="${(high - low) * scale}" fill="none" stroke="#425d72" />`
  for (const f of [0, 0.25, 0.5, 0.75, 1]) {
    const r = left + f * (right - left),
      z = low + f * (high - low)
    if ((right - left) * scale >= 150 || f === 0 || f === 1)
      plot += line(X(r), Y(low), X(r), Y(low) + 4, ink) + text(X(r), Y(low) + 17, fmt(r, 4))
    if ((high - low) * scale >= 95 || f === 0 || f === 1)
      plot += line(X(left) - 4, Y(z), X(left), Y(z), ink) + text(X(left) - 8, Y(z) + 4, fmt(z, 4), 'end')
  }
  plot += text(X(left) - 12, Y(high) - 10, 'Z (m)', 'end') + text(220, Y(low) + 35, 'R (m)')
  return `<div class="core-view"><div class="pair"><h3>目标区放大 · ${componentName(component)}</h3><small>${tickG(detail.min_G)} 至 ${tickG(detail.max_G)} G</small></div>
    <svg viewBox="0 -6 430 315" role="img" aria-label="目标区磁场等高线">${plot}</svg>${nullBar(detail, component)}</div>`
}

// 反演、归档与设计目标共用叉形标记，图内不叠加点号或文字。
const lcfs = '#df302b'
const saddle = '#c42187'
const efitColor = '#7044bf'
export const xRole = (p) =>
  ({ active: '主 X 点', near: '近边界鞍点', secondary: '次级候选', outer: '外部鞍点' })[p.role]

export function crossMark(x, y, color, size = 4) {
  const d = `M${-size} ${-size} L${size} ${size} M${-size} ${size} L${size} ${-size}`
  return `<g class="x-mark" transform="translate(${x} ${y})" fill="none"><path d="${d}" stroke="white" stroke-width="4.2"/><path d="${d}" stroke="${color}" stroke-width="2.2"/></g>`
}

function nullMark(point, X, Y, size = 4) {
  const [r, z] = point.point_m
  return (
    `<g data-null="${point.role}"><title>${xRole(point)} (${fmt(r, 5)}, ${fmt(z, 5)}) m · ψN = ${fmt(point.psiN, 6)}</title>` +
    crossMark(X(r), Y(z), saddle, size) +
    '</g>'
  )
}

// 各点的分支仍取自己的临界磁通。只统一颜色和显隐，不把不同磁通的两条线接在一起。
function platePaths(rows, path, color, width) {
  let html = ''
  for (const point of rows) {
    const primary = point.role === 'active'
    for (const branch of point.plateBranches || []) {
      html += `<g data-branch="${primary ? 'leg' : 'local'}"><title>${xRole(point)} · ψN = ${fmt(point.psiN, 6)}</title>`
      html += path(branch, color, primary ? width : width * 0.6) + '</g>'
    }
  }
  return html
}

// 分别放大上下偏滤器。只画原始网格上求出的分支，坐标轴等比例，比较模式切换不再反演。
export function divertorDetail(machine, result) {
  const rows = result.divertorNulls,
    ref = result.reference?.divertorNulls || []
  const views = []
  for (const side of ['upper', 'lower']) {
    const title = side === 'upper' ? '上偏滤器' : '下偏滤器'
    const local = [...rows, ...ref].filter((p) => p.side === side)
    if (!local.length) continue
    const extent = (j) => {
      const values = local.map((p) => p.point_m[j])
      return [Math.min(...values), Math.max(...values)]
    }
    const [left, right] = extent(0),
      [bottom, top] = extent(1)
    const scale = 178 / Math.max(0.38, right - left + 0.18, top - bottom + 0.16)
    const X = (r) => 125 + (r - (left + right) / 2) * scale,
      Y = (z) => 109 - (z - (bottom + top) / 2) * scale
    const path = shape(X, Y),
      id = 'detail-' + side
    let svg = `<svg viewBox="0 0 228 226" role="img" aria-label="${title}局部磁面">
      <defs><clipPath id="${id}"><rect x="36" y="20" width="178" height="178"/></clipPath></defs>
      <rect x="36" y="20" width="178" height="178" fill="#fbfcfe" stroke="#b2c3d7"/>`
    svg += text(125, 13, title, 'middle', ink, 12)
    for (let j = -2; j <= 2; j++) {
      const r = (Math.round((left + right) * 5) + j) / 10,
        z = (Math.round((bottom + top) * 5) + j) / 10
      if (X(r) > 37 && X(r) < 213)
        svg += line(X(r), 20, X(r), 198, '#e4eaf2') + text(X(r), 211, r, 'middle', ink, 10)
      if (Y(z) > 21 && Y(z) < 197)
        svg += line(36, Y(z), 214, Y(z), '#e4eaf2') + text(32, Y(z) + 3, z, 'end', ink, 10)
    }
    svg += text(125, 224, 'R (m)', 'middle', ink, 10) + text(33, 13, 'Z (m)', 'end', ink, 10)
    svg += `<g clip-path="url(#${id})">`
    for (const part of limiterPaths(machine)) svg += path(part, '#899aaf', 1.2)
    for (const plate of Object.values(machine.divertor)) svg += path(plate, '#50647b', 1.3, '#d2dce7')
    svg +=
      '<g class="null-solution"><g class="null-branches">' + path(result.boundary, lcfs, 1.75, 'none', true)
    for (const p of rows.filter((p) => p.side === side))
      for (const pts of p.paths) svg += path(pts, lcfs, p.role === 'active' ? 1.45 : 1.05)
    svg += '</g><g class="null-edge">'
    for (const line of result.edgeContours) svg += path(line, lcfs, 1.65)
    svg += '</g></g>'
    if (ref.length) {
      svg +=
        '<g class="null-reference"><g class="null-branches">' +
        path(result.reference.boundary, efitColor, 1.35, 'none', true)
      for (const p of ref.filter((p) => p.side === side)) {
        for (const pts of p.paths) svg += path(pts, efitColor, 1.35)
      }
      svg += '</g><g class="null-edge">'
      for (const line of result.reference.edgeContours) svg += path(line, efitColor, 1.35)
      svg += '</g>'
      for (const p of ref.filter((p) => p.side === side)) {
        const [r, z] = p.point_m
        svg += `<g><title>EFIT (${fmt(r, 5)}, ${fmt(z, 5)}) m · ψN = ${fmt(p.psiN, 6)}</title>${crossMark(X(r), Y(z), efitColor, 4.2)}</g>`
      }
      svg += '</g>'
    }
    svg += '<g class="null-solution">'
    rows.forEach((p) => {
      if (p.side === side) svg += nullMark(p, X, Y, 3.2)
    })
    views.push(svg + '</g></g></svg>')
  }
  return '<div class="null-views">' + views.join('') + '</div>'
}

export function crossSection(d, c, task, q, result, baseline = null) {
  let [left, right, base, top] = c.bounds
  if (result.bounds) {
    // 视图要容纳外侧线圈。计算网格仍止于真空室包围矩形。
    left = Math.min(result.bounds[0], ...d.coils.map((v) => v.r - v.width / 2)) - 0.045
    right = Math.max(result.bounds[1], ...d.coils.map((v) => v.r + v.width / 2)) + 0.045
    base = Math.min(result.bounds[2], ...d.coils.map((v) => v.z - v.height / 2)) - 0.045
    top = Math.max(result.bounds[3], ...d.coils.map((v) => v.z + v.height / 2)) + 0.045
  }
  const scale = Math.min(326 / (right - left), 548 / (top - base))
  const X = (r) => 212 + (r - (left + right) / 2) * scale,
    Y = (z) => 287 - (z - (base + top) / 2) * scale
  const path = shape(X, Y),
    p = result,
    current = p.currents_A || c.currents_A
  const clip = d.limiter
  const limit = `<path d="M${clip.map(([r, z]) => X(r) + ' ' + Y(z)).join('L')}Z"/>`
  let s = `<svg viewBox="-12 0 450 604" role="img" aria-label="装置极向截面"><defs><clipPath id="limit">${limit}</clipPath>
   </defs>`
  // 物理坐标等比例显示，避免把伸长比画错。采用 0.5 m 主刻度。
  for (let i = Math.ceil(left * 2); i <= 2 * right; i++) {
    const x = X(i / 2)
    s += line(x, Y(base), x, Y(top), '#edf1f7') + text(x, Y(base) + 18, i / 2)
  }
  for (let i = Math.ceil(base * 2); i <= 2 * top; i++) {
    const y = Y(i / 2)
    s +=
      line(X(left), y, X(right), y, i === 0 ? '#c6d2e2' : '#edf1f7') +
      text(Math.max(15, X(left) - 40), y + 4, i / 2, 'end')
  }
  if (task === 'mesh' && q.show.grid) s += fieldGrid(p, X, Y)
  s += text(212, 600, task === 'mesh' ? 'X = R (m)' : 'R (m)') + text(X(left) - 9, 15, 'Z (m)', 'end')
  let bar = ''
  const key = []
  // 启动时画出所选冷共振层。菱形重心来自独立的自由边界求解。
  if (p.resonance) {
    const layer = p.resonance
    const x = X(layer.R_res_m)
    const label = `${layer.frequency_GHz} GHz 共振层`
    s += `<line data-layer="ec-layer" x1="${x}" x2="${x}" y1="${Y(base)}" y2="${Y(top)}" clip-path="url(#limit)" stroke="#963597" stroke-width="2" stroke-dasharray="6 3"><title>${label}，n=${layer.harmonic}，R=${fmt(layer.R_res_m, 5)} m</title></line>`
    key.push([label, '#963597', 'ec-layer', 'dashed'])
  }
  if (p.maps) {
    const name = q.component || 'Bz'
    const data = p.maps[name]
    s += fieldBands(data, X, Y, name)
    bar = data.isolines ? nullBar(data, name) : scaleBar(data.levels, name + ' / G')
  }
  const equilibrium = ['fixed', 'free', 'inverse'].includes(task)
  const nulls = p.divertorNulls || []
  const closed = '#234cbc',
    opened = '#009899',
    fit = '#dd8100',
    targetX = '#7634da',
    secondaryX = '#bc5009',
    strike = '#3c8a21',
    limitColor = '#283643',
    vvColor = '#889db3'
  if (p.layers) {
    // 全域画开放支。先铺淡色域外延伸，再在限制器内强调可达部分。
    const { open, external, separatrix } = p.layers
    const paths = (curves, color, width) => curves.map((pts) => path(pts, color, width)).join('')
    s += `<g data-layer="open">${paths(external, '#9cb5bb', 0.75)}${paths(open, '#99c1c1', 0.8)}<g clip-path="url(#limit)">${paths(open, opened, 1.04)}</g></g>`
    s += `<g data-layer="closed">${paths(p.layers.closed, closed, 1.13)}</g>`
    const compare = task === 'free' && p.surfaceErrors?.length && q.target_surfaces
    if (p.layers.closed.length) key.push([compare ? '自由边界磁面' : '闭合磁力线', closed, 'closed'])
    if (compare) {
      // 虚线直接取自固定域 GS 解。只叠加两次求解都得到的 ψN 层，不按路径序号猜测。
      const paired = new Set(p.surfaceErrors.map((v) => v.psiN.toFixed(8)))
      const curves = compare.closed.filter((_, i) => paired.has(compare.closedLevels[i].toFixed(8)))
      s += `<g data-layer="fixed-surfaces" stroke-dasharray="3 4">${paths(curves, fit, 1.1)}</g>`
      key.push(['固定边界磁面', fit, 'fixed-surfaces', 'dashed'])
    }
    if (open.length || external.length) key.push(['开放磁力线', opened, 'open'])
    // 反演只在下方 LCFS 图层画到靶板的分支，避免再次覆盖整条闭合磁面。
    if (task !== 'inverse' && separatrix.length) {
      const color = task === 'fixed' ? '#955431' : '#b14d16'
      s += `<g data-layer="separatrix" clip-path="url(#limit)">${paths(separatrix, color, 1.65)}</g>`
      key.push([task === 'fixed' ? '拟合分离面' : '分离面', color, 'separatrix'])
    }
  } else if (p.lines && !p.maps) {
    for (const pts of p.lines) s += path(pts, closed, 1.1, 'none', false, 'data-layer="closed"')
    if (p.lines.length) key.push([task === 'fixed' ? '闭合磁力线' : 'ψ 等值线', closed, 'closed'])
  }
  for (const edge of ['inner', 'outer'])
    s += path(d.vessel[edge], vvColor, 1.25, 'none', true, 'data-layer="vessel"')
  for (const part of limiterPaths(d))
    s += path(part, limitColor, 1.8, 'none', false, 'data-layer="limiter" data-limiter-part')
  for (const pts of Object.values(d.divertor))
    s += path(pts, limitColor, 2.3, 'none', false, 'data-layer="limiter"')
  if (p.boundary) {
    const target = task === 'null',
      color = target ? '#a04612' : lcfs
    const label = target
      ? '目标区'
      : task === 'fixed'
        ? '目标 LCFS'
        : p.type === 'unresolved' || (task === 'inverse' && !p.converged)
          ? '候选边界'
          : q.lcfsLabel || 'LCFS'
    if (target) s += path(p.boundary, '#ffffff', 3.4, 'none', true)
    s += `<g data-layer="${target ? 'window' : 'lcfs'}">`
    s += path(p.boundary, color, target ? 2 : 2.55, 'none', true, target ? 'stroke-dasharray="5 3"' : '')
    if (task === 'inverse' && p.converged) s += platePaths(nulls, path, color, 2)
    s += '</g>'
    key.push([label, color, target ? 'window' : 'lcfs'])
  }
  if (p.controls) {
    // 固定边界的目标磁通和真实鞍点磁通可能略有差异，分别绘制以便核对。
    if (p.fittedLines?.length) {
      for (const pts of p.fittedLines)
        s += path(
          pts,
          fit,
          1.7,
          'none',
          false,
          'data-layer="fitted" stroke-dasharray="3 4" clip-path="url(#limit)"',
        )
      key.push(['拟合等磁通线', fit, 'fitted', 'dashed'])
    }
    for (const [i, v] of p.controls.entries()) {
      if (v.kind === 'lcfs') continue
      if (v.kind === 'secondary' || v.kind === 'x') {
        const secondary = v.kind === 'secondary'
        s += `<g data-layer="${secondary ? 'secondary-x' : 'target-x'}"><title>目标权重 ${v.weight}</title>${crossMark(X(v.r), Y(v.z), secondary ? secondaryX : targetX, 4.8)}</g>`
        continue
      }
      s += `<g data-layer="strike">${dot(X(v.r), Y(v.z), 3.9, strike, `${i + 1} · 权重 ${v.weight}`)}</g>`
    }
    if (p.controls.some((p) => p.kind === 'x')) key.push(['目标 X 点', targetX, 'target-x', 'cross'])
    if (p.controls.some((p) => p.kind === 'secondary'))
      key.push(['目标次级 X 点', secondaryX, 'secondary-x', 'cross'])
    if (p.controls.some((p) => p.kind === 'strike')) key.push(['目标打击点', strike, 'strike', 'point'])
  }
  // 局部磁通驻点与设计目标分层显示，不能把目标标记当作已经求出的次级 X 点。
  if (p.secondaryChecks?.some((item) => item.saddle_m)) {
    const color = '#107049'
    for (const item of p.secondaryChecks) {
      if (!item.saddle_m) continue
      const [r, z] = item.saddle_m
      s += `<g data-layer="local-saddle"><title>附近鞍点 (${fmt(r, 4)}, ${fmt(z, 4)}) m</title>${crossMark(X(r), Y(z), color)}</g>`
    }
    key.push(['附近鞍点', color, 'local-saddle', 'cross'])
  }
  if (p.target) {
    s += path(p.target, targetX, 1.8, 'none', true, 'data-layer="target" stroke-dasharray="5 3"')
    key.push(['目标 LCFS', targetX, 'target', 'dashed'])
  }
  if (p.reference) {
    const refColor = efitColor
    s += `<g data-layer="reference" stroke-dasharray="5 3">${platePaths(p.reference.divertorNulls || [], path, refColor, 1.6)}</g>`
    s += path(
      p.reference.boundary,
      refColor,
      2.1,
      'none',
      true,
      'data-layer="reference" stroke-dasharray="5 3"',
    )
    for (const [label, point] of [
      ['磁轴', p.reference.axis],
      ['下 X 点', p.reference.lowerX],
      ['上 X 点', p.reference.upperX],
      ...(p.reference.divertorNulls || [])
        .filter((row) => row.role !== 'active')
        .map((row) => [xRole(row), row.point_m]),
    ]) {
      if (!point) continue
      const [r, z] = point
      if (label !== '磁轴') {
        s += `<g data-layer="reference"><title>EFIT (${fmt(r, 4)}, ${fmt(z, 4)}) m</title>${crossMark(X(r), Y(z), refColor, 4.8)}</g>`
        continue
      }
      s += `<circle data-layer="reference" cx="${X(r)}" cy="${Y(z)}" r="4.4" fill="none" stroke="${refColor}" stroke-width="1.8"><title>EFIT ${label} (${fmt(r, 4)}, ${fmt(z, 4)}) m</title></circle>`
    }
    key.push(['归档 EFIT', refColor, 'reference', 'dashed'])
  }
  // 参照曲线只在绘图时叠加，不传入求解器，也不参与 PF 拟合。
  if (task === 'free' && baseline?.boundary && baseline !== result) {
    const oldColor = '#96631c'
    s += path(baseline.boundary, oldColor, 1.9, 'none', true, 'data-layer="old-lcfs" stroke-dasharray="6 3"')
    key.push([q.baselineLabel || '参照 LCFS', oldColor, 'old-lcfs', 'dashed'])
  }
  if (p.profiles?.currentCentroid_m) {
    const [r, z] = p.profiles.currentCentroid_m
    s += `<g data-layer="centroid" data-scale="${scale}" data-left="${X(0)}" data-zero="${Y(0)}"
      transform="translate(${X(r)},${Y(z)})"><title>电流重心 R = ${fmt(r, 5)} m</title>
      <path d="M0,-4.5 L4.5,0 L0,4.5 L-4.5,0 Z" fill="#bd3212" stroke="white" stroke-width="1.1"/></g>`
    key.push(['电流重心', '#bd3212', 'centroid', 'point'], ['磁轴', ink, 'axis', 'point'])
  }
  if (p.axis) {
    const [r, z] = p.axis,
      x = X(r),
      y = Y(z)
    s +=
      '<g data-layer="axis">' +
      dot(x, y, 5, 'white') +
      dot(x, y, 3, ink, '磁轴 R = ' + fmt(r, 5) + ' m') +
      '</g>'
    if (!nulls.length)
      for (const [a, b] of p.xpoints || []) {
        const xx = X(a),
          yy = Y(b)
        s +=
          `<g data-layer="saddle" data-xpoint="${fmt(a, 5)},${fmt(b, 5)}"><title>X 点 R = ${fmt(a, 5)} m，Z = ${fmt(b, 5)} m</title>` +
          crossMark(xx, yy, saddle) +
          '</g>'
      }
    if (p.xpoints?.length || nulls.length)
      key.push([task === 'fixed' ? '拟合场 X 点' : 'X 点', saddle, 'saddle', 'cross'])
  }
  if (task === 'mesh') {
    for (const cell of p.cells) {
      const tip = `${cell.material} · ${fmt(cell.resistance_ohm * 1e6, 2)} μΩ`
      s += `<g data-material="${esc(cell.material)}"><title>${esc(tip)}</title>${path(cell.polygon, '#435a72', 0.42, wallColor(cell.material), true)}</g>`
    }
    for (const m of d.vessel.materials) key.push([m.name, wallColor(m.name)])
    if (q.show.grid) key.push(['磁场格点', '#5485c3'])
  }
  if (task === 'shot') {
    const max = Math.max(1, ...p.Kphi_A_m.map(Math.abs))
    p.cells.forEach((cell, j) => {
      const v = p.Kphi_A_m[j]
      s += `<g data-wall="${j}"><title>VV ${j + 1} · ${fmt(v / 1000)} kA/m</title>${path(cell.polygon, '#354454', 0.28, tone(v / max), true)}</g>`
    })
    bar = scaleBar(
      Array.from({ length: 21 }, (_, i) => ((i - 10) * max) / 10000),
      'Kφ / kA/m',
    )
  }
  if (['field', 'inverse'].includes(task)) {
    const mptColor = task === 'inverse' ? '#477b18' : green
    const mpnColor = task === 'inverse' ? '#67416a' : purple
    for (const item of [...d.probes, ...d.loops]) {
      const color = item.group === 'MPT' ? mptColor : item.group === 'MPN' ? mpnColor : orange
      s += `<g data-layer="${item.group || 'FLUX'}">${dot(X(item.r), Y(item.z), item.name === (q.probe || q.sensor) ? 5 : 1.7, color, item.name)}</g>`
    }
    key.push(
      ['MPT', mptColor, 'MPT', 'point'],
      ['MPN', mpnColor, 'MPN', 'point'],
      ['FLUX', orange, 'FLUX', 'point'],
    )
  }
  const cs = d.coils.find((c) => c.name === 'CS')
  for (const item of d.coils) {
    if (task === 'null' && d.null_coils && !d.null_coils.includes(item.name) && item.name !== 'CS') continue
    const { r, z, name, width, height, shear_deg } = item,
      angle = (shear_deg * Math.PI) / 180
    const box = [
      [-1, -1],
      [1, -1],
      [1, 1],
      [-1, 1],
    ].map(([x, y]) => {
      x *= width / 2
      y *= height / 2
      return [r + x + (angle > 0 ? y / Math.tan(angle) : 0), z + y + (angle < 0 ? x * Math.tan(angle) : 0)]
    })
    const I = current[name] || 0
    const waiting = task === 'fixed' && p.step != null && q.groups.flat().includes(name)
    const color = waiting
      ? '#c5d0dc'
      : task === 'mesh'
        ? name === q.coil
          ? '#f8b56b'
          : '#b8c6d6'
        : I > 0
          ? '#e58645'
          : I < 0
            ? '#367ac1'
            : '#c5d0dc'
    const sameHeight = d.coils.filter((other) => Math.abs(other.z - z) < 0.03).sort((a, b) => a.r - b.r)
    const leftSide =
      sameHeight.length > 1 ? sameHeight[0].name === name : r < (left + right) / 2 && shear_deg === 90
    const tip =
      task === 'mesh'
        ? `${name} · ${item.nx * q.factor} × ${item.ny * q.factor}`
        : `${name} · ${waiting ? '待拟合，参考 ' : ''}${fmt(I / 1000)} kA`
    s += `<g data-coil="${esc(name)}"><title>${esc(tip)}</title>${path(box, '#405976', 0.85, color, true)}</g>`
    {
      // PF1 和 PF2 靠近中心柱。文字放在 CS 的外侧，避免遮住线圈。
      let edge = Math.min(...box.map((p) => p[0]))
      if (cs && Math.abs(z - cs.z) < cs.height / 2) edge = Math.min(edge, cs.r - cs.width / 2)
      const x = leftSide ? X(edge) - 5 : X(Math.max(...box.map((p) => p[0]))) + 5
      const y = Y(z) + (name === 'CS' ? -10 : 4)
      const side = leftSide ? 'end' : 'start'
      s += `<text class="coil-name" x="${x}" y="${y}" text-anchor="${side}">${esc(name)}</text>`
      if (task === 'null' && I !== 0) {
        s += `<text class="contour-value" x="${x}" y="${y + 12}" text-anchor="${side}" fill="#8a4117">${fmt(I / 1000, 2)}</text>`
      }
    }
  }
  if (task === 'mesh') {
    s += diagnosticShapes(d, p, q, path, X, Y)
    for (const [label, color] of [
      ['MPT', green],
      ['MPN', purple],
      ['FLUX', orange],
    ]) {
      if (q.show[label]) key.push([label, color])
    }
    key.push(['限制器', limitColor])
  } else key.push(['限制器', limitColor, 'limiter'], ['真空室', vvColor, 'vessel'])
  for (const point of nulls) s += `<g data-layer="saddle">${nullMark(point, X, Y)}</g>`
  return s + '</svg>' + bar + legend(key, equilibrium)
}

// 全部曲线共用黑色四边框和轴名，等高线与装置截面仍按物理坐标等比例绘制。
export function chartAxes(left, top, right, bottom, xlabel, ylabel, expanded = false) {
  const y = (top + bottom) / 2,
    x = (left + right) / 2
  return `<rect class="axis-box" x="${left}" y="${top}" width="${right - left}" height="${bottom - top}" fill="none" stroke="black"/>
    <g font-size="${expanded ? 20 : 15}" text-anchor="middle">
    <text class="axis-y" transform="translate(${expanded ? 23 : 15} ${y}) rotate(-90)">${esc(ylabel)}</text>
    <text class="axis-x" x="${x}" y="${bottom + (expanded ? 46 : 34)}">${esc(xlabel)}</text></g>`
}
