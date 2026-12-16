import { numericValue, setNumericValue } from './numbers.js'
import {
  boundaryHandles,
  checkBoundary,
  describe,
  isBoundaryPoint,
  makeD,
  moveHandle,
  reshape,
  sampleBoundary,
} from './shape.js'
// LCFS 交互编辑器。只在“应用”时更新工况。打击点和次级 X 点都不参与闭合轮廓插值。
import { fmt, esc, crossMark, crossSection, bindLayers, limiterPaths } from './plot.js'

function closest(point, segments) {
  let best = { distance: Infinity }
  for (const [a, b, id] of segments) {
    const dx = b[0] - a[0],
      dz = b[1] - a[1]
    const t = Math.min(
      1,
      Math.max(0, ((point.r - a[0]) * dx + (point.z - a[1]) * dz) / (dx * dx + dz * dz || 1)),
    )
    const r = a[0] + dx * t,
      z = a[1] + dz * t,
      distance = Math.hypot(point.r - r, point.z - z)
    if (distance < best.distance) best = { distance, r, z, id }
  }
  return best
}

// 工况的原始边界可能有几百个点。抽取各象限的代表点时保留四个极值，
// 否则仅按数组下标等间隔抽取，很容易改变三角形变或伸长比。
function knotList(boundary) {
  const data = boundary.slice()
  if (data[0].every((v, i) => v === data.at(-1)[i])) data.pop()
  const anchors = new Set()
  for (const axis of [0, 1]) {
    const x = data.map((p) => p[axis])
    anchors.add(x.indexOf(Math.max(...x)))
    anchors.add(x.indexOf(Math.min(...x)))
  }
  const sorted = [...anchors].sort((a, b) => a - b)
  const selected = new Set()
  sorted.forEach((start, j) => {
    const end = sorted[j + 1] ?? sorted[0] + data.length
    for (let i = 0; i < 4; i++) selected.add(Math.round(start + (i * (end - start)) / 4) % data.length)
  })
  return [...selected]
    .sort((a, b) => a - b)
    .map((i) => {
      const [r, z] = data[i]
      return { r, z, kind: 'lcfs', weight: 1 }
    })
}

// 整体调整只改变目标 LCFS，默认保留工况中的压力剖面参考半径。
// 切换至逐点模式时写入编辑器草稿，只有“应用并求解”会修改工作台参数。
export function openDesigner(d, work, q, preset, apply) {
  const dlg = document.createElement('dialog')
  dlg.className = 'designer'
  document.body.append(dlg)
  dlg.innerHTML = `<div class="top"><h2>编辑 LCFS</h2><button id="discard">取消</button></div>
    <div class="design-body">
      <svg viewBox="0 0 396 608" aria-label="边界控制点"></svg>
      <div class="design-list">
        <div class="shape-tabs"><button id="bulkShape">整体调形</button><button id="pointShape">逐点微调</button></div>
        <div class="tools">
          <button id="fromCase">工程边界</button><button id="divertor">偏滤器</button>
          <button id="newD" title="按工况参考参数建立光滑 D 形，清空 X 点与打击点">D 形</button>
          <button id="restoreDraft" class="link">恢复打开时的边界</button>
        </div>
        <div id="shapePanel">
          <p id="shapeHint"></p>
          <div id="shapeInputs"></div>
          <label class="shape-choice"><input type="checkbox" id="linkDelta">上下三角形变联动</label>
          <p>R₀、Z₀ 为边界的几何中心。κ 为高宽比。δ 为顶点相对几何中心向内的偏移量除以 a。</p>
        </div>
        <div id="pointPanel" hidden>
          <div class="point-tools">
            <select aria-label="点击添加点类型"><option value="lcfs">添加 LCFS 点</option><option value="x">添加主 X 点</option><option value="secondary">添加次级 X 点</option><option value="strike">添加打击点</option></select>
            <label><input type="checkbox" id="allKnots">全部轮廓点</label>
            <label id="extraChoice"><input type="checkbox" id="extraKnots"><span></span></label>
          </div>
          <p id="knotHint"></p>
          <div class="point-table"><table><thead><tr><th>点</th><th>类型</th><th>R / m</th><th>Z / m</th><th>权重</th><th></th></tr></thead><tbody></tbody></table></div>
        </div>
        <label class="shape-choice"><input type="checkbox" id="syncShape">同时更新求解参考值和自由边界初值</label>
        <p>同步时，参考 R₀ 也会影响电流剖面，初值 δ 取上下平均值。</p>
      </div>
    </div><div class="actions"><span id="shapeMessage" role="status"></span><button id="solveShape" class="primary">应用并求解</button></div>`
  const el = (s) => dlg.querySelector(s),
    svg = el('svg'),
    tbody = el('tbody')
  dlg.onclose = () => dlg.remove()
  dlg.showModal()
  const engineering = knotList(work.boundary)
  const original = structuredClone(q.controls?.length ? q.controls : engineering)
  let points,
    handles,
    visible,
    initial,
    base,
    target,
    drag = null,
    active = 0,
    bulk = true
  const wall = d.vessel.outer,
    plates = Object.values(d.divertor)
  const segs = plates.flatMap((line) => line.slice(1).map((v, i) => [line[i], v, i]))
  const r0 = Math.min(...wall.map((p) => p[0])),
    r1 = Math.max(...wall.map((p) => p[0]))
  const z0 = Math.min(...wall.map((p) => p[1])),
    z1 = Math.max(...wall.map((p) => p[1]))
  const scale = Math.min(305 / (r1 - r0), 536 / (z1 - z0))
  const X = (r) => 198 + (r - (r0 + r1) / 2) * scale,
    Y = (z) => 298 - (z - (z0 + z1) / 2) * scale
  const xy = (p) => [p.r, p.z],
    screen = ([r, z]) => X(r) + ' ' + Y(z)
  const snap = (p) => {
    if (p.kind === 'strike' && segs.length) {
      const { r, z } = closest(p, segs)
      Object.assign(p, { r, z })
    }
  }
  const line = (path, color, width = 1.5, closed = false) =>
    `<path fill="none" stroke="${color}" stroke-width="${width}" d="M${path.map(screen).join('L')}${closed ? 'Z' : ''}"/>`
  const structure =
    line(wall, '#9aabbe', 2, true) +
    line(d.vessel.inner, '#9aabbe', 1, true) +
    limiterPaths(d)
      .map((part) => line(part, '#40556c', 2))
      .join('') +
    plates.map((p) => line(p, '#168470', 3)).join('')
  const controls = [
    ['r0', '中心 R₀ · m', r0, r1, 0.001],
    ['z0', '中心 Z₀ · m', z0, z1, 0.001],
    ['a', '小半径 a · m', 0.01, (r1 - r0) / 2, 0.001],
    ['kappa', '伸长比 κ', 0.5, 3.5, 0.01],
    ['deltaTop', '上三角形变 δᵤ', -0.95, 0.95, 0.01],
    ['deltaBottom', '下三角形变 δₗ', -0.95, 0.95, 0.01],
  ]

  function message(text, error = false) {
    el('#shapeMessage').textContent = text
    el('#shapeMessage').className = error ? 'warn' : ''
    el('#solveShape').disabled = error
  }

  function draw() {
    const curve = sampleBoundary(points)
    const check = checkBoundary(curve, [r0, r1, z0, z1], d.limiter)
    const shape = describe(curve)
    let s = structure
    // 蓝色为实际送入后端的折线，灰色虚线为本轮调整前的轮廓。
    if (bulk && initial) {
      s += '<g stroke-dasharray="5 4">' + line(sampleBoundary(initial), '#8695aa', 1.6, true) + '</g>'
    }
    if (curve.length)
      s += `<path data-shape="lcfs" d="M${curve.map(screen).join('L')}Z" fill="#2066dc0c" stroke="${check.error ? '#be3c24' : '#1458e6'}" stroke-width="2.4"/>`
    let label = ''
    if (bulk && shape) {
      const { a, kappa, r0: r, z0: z } = shape
      s +=
        '<g stroke-dasharray="3 3">' +
        line(
          [
            [r - a, z],
            [r + a, z],
          ],
          '#80a9de',
          1,
        ) +
        line(
          [
            [r, z - a * kappa],
            [r, z + a * kappa],
          ],
          '#80a9de',
          1,
        ) +
        '</g>'
      s += `<circle cx="${X(r)}" cy="${Y(z)}" r="3" fill="#1458e6"><title>几何中心</title></circle>`
      label = `宽 ${fmt(2 * a, 3)} m　 高 ${fmt(2 * a * kappa, 3)} m　 κ ${fmt(kappa, 3)}`
    } else {
      label = `R = ${fmt(points[active]?.r, 4)} m　 Z = ${fmt(points[active]?.z, 4)} m`
    }
    let number = 0
    points.forEach((p, i) => {
      if (bulk && p.kind === 'lcfs') return
      if (!bulk && !visible.includes(i)) return
      number++
      const color = { x: '#8b40c5', secondary: '#bc5009', lcfs: '#165bd1', strike: '#008072' }[p.kind]
      if (p.kind === 'x' || p.kind === 'secondary') {
        // 透明命中区保留拖动手感，图上只画叉号。
        s += `<g data-point="${i}" transform="translate(${X(p.r)} ${Y(p.z)})"><circle r="10" fill="transparent"/>${crossMark(0, 0, color, !bulk && active === i ? 8 : 5.5)}</g>`
        return
      }
      const prefix = p.kind === 'strike' ? 'S' : ''
      s += `<g data-point="${i}" transform="translate(${X(p.r)} ${Y(p.z)})">
        <circle r="${!bulk && active === i ? 10 : 7}" fill="${color}" stroke="white" stroke-width="1.6"/>
        <text x="11" y="-6" font-size="13" fill="${color}">${prefix}${number}</text></g>`
    })
    svg.innerHTML =
      s + `<text x="198" y="599" font-size="13" text-anchor="middle" fill="#415e7e">${label}</text>`
    Array.from(tbody.rows).forEach((r) => r.classList.toggle('selected', Number(r.dataset.index) === active))
    if (check.error) message(check.error, true)
    else if (check.outside) message('轮廓触及或越过限制器，请用自由边界回算核对。')
    else
      message(
        bulk
          ? '蓝线为目标 LCFS，灰色虚线为调整前的边界。'
          : '蓝色为边界点，紫色为主 X 点，橙色为次级 X 点，绿色为打击点。',
      )
  }

  function startShape() {
    el('#pointShape').disabled = false
    initial = structuredClone(points)
    base = describe(sampleBoundary(initial))
    if (!base) {
      mode(false)
      return
    }
    target = { ...base }
    el('#shapeHint').textContent = points.some((p) => p.kind !== 'lcfs')
      ? '主 X 点跟随轮廓移动，次级 X 点和打击点保持原位。逐点微调可单独修改位置及权重。'
      : '滑动或输入数值调整整条边界。选择“偏滤器”可同时设置 X 点与打击点。'
    el('#linkDelta').checked = Math.abs(base.deltaTop - base.deltaBottom) < 1e-5
    el('#shapeInputs').innerHTML = controls
      .map(
        ([key, label, min, max, step]) =>
          `<div class="shape-row"><label for="shape-${key}">${label}</label>
      <input type="range" aria-label="${label} 滑动条" min="${min}" max="${max}" step="${step}" value="${target[key]}" data-param="${key}">
      <input type="number" step="any" required id="shape-${key}" data-param="${key}" ${numericValue(target[key])}></div>`,
      )
      .join('')
    draw()
  }

  function incomplete(text) {
    // 未生成有效几何草稿时，防止切换到逐点模式误把上一次的草稿当作当前结果。
    el('#pointShape').disabled = true
    message(text, true)
  }
  // 计算始终使用未舍入的目标值。仅未聚焦的数字框呈现两位有效数字。
  function preview(key, value) {
    target[key] = value
    if (el('#linkDelta').checked && key.startsWith('delta')) {
      target.deltaTop = value
      target.deltaBottom = value
    }
    for (const input of el('#shapeInputs').querySelectorAll('input')) {
      if (input === document.activeElement) continue
      const v = target[input.dataset.param]
      if (input.type === 'range') input.value = v
      else setNumericValue(input, v)
    }
    if (!(target.a > 0 && target.kappa > 0)) return incomplete('小半径和伸长比必须为正数。')
    if (Math.abs(target.deltaTop) >= 1 || Math.abs(target.deltaBottom) >= 1)
      return incomplete('三角形变须大于 −1 且小于 1。')
    el('#pointShape').disabled = false
    points = reshape(initial, base, target)
    draw()
  }
  el('#shapeInputs').oninput = (e) => {
    const input = e.target
    if (!Number.isFinite(input.valueAsNumber)) return incomplete('请填写完整的形状参数。')
    preview(input.dataset.param, input.valueAsNumber)
  }
  el('#linkDelta').onchange = (e) => {
    if (e.target.checked) preview('deltaTop', target.deltaTop)
  }
  function mode(isBulk) {
    bulk = isBulk
    el('#shapePanel').hidden = !bulk
    el('#pointPanel').hidden = bulk
    el('#bulkShape').setAttribute('aria-pressed', String(bulk))
    el('#pointShape').setAttribute('aria-pressed', String(!bulk))
    svg.classList.toggle('bulk-preview', bulk)
    if (bulk) startShape()
    else render()
  }
  el('#bulkShape').onclick = () => {
    if (!bulk) mode(true)
  }
  el('#pointShape').onclick = () => {
    if (bulk) mode(false)
  }
  function load(next) {
    points = structuredClone(next)
    handles = boundaryHandles(points)
    el('#allKnots').checked = el('#extraKnots').checked = false
    drag = null
    active = 0
    mode(bulk)
  }
  el('#allKnots').onchange = el('#extraKnots').onchange = render
  const rowFor = (i) => tbody.querySelector(`tr[data-index="${i}"]`)
  const move = (i, position) => moveHandle(points, el('#allKnots').checked ? null : handles, i, position)
  function render() {
    const all = el('#allKnots').checked
    const extra = points.filter((p) => !isBoundaryPoint(p)).length
    el('#extraChoice').hidden = !extra
    el('#extraChoice span').textContent = '打击点与次级 X 点 (' + extra + ')'
    visible = points
      .map((_, i) => i)
      .filter((i) => (isBoundaryPoint(points[i]) ? all || handles.has(i) : el('#extraKnots').checked))
    if (!visible.includes(active)) active = visible[0]
    const count = visible.filter((i) => isBoundaryPoint(points[i])).length
    el('#knotHint').textContent =
      `显示 ${count} 个轮廓点，主 X 点计入轮廓。` +
      (all ? '拖动只移动选中点。' : '拖动会平滑带动邻近曲线。') +
      '点击空白处加点。权重越大，拟合越重视该点。'
    tbody.innerHTML = visible
      .map((index, i) => {
        const p = points[index]
        return `<tr data-index="${index}"><td>${i + 1}</td><td><select aria-label="点 ${i + 1} 类型">${[
          ['lcfs', 'LCFS'],
          ['x', '主 X 点'],
          ['secondary', '次级 X 点'],
          ['strike', '打击点'],
        ]
          .map(([v, name]) => `<option value="${v}" ${p.kind === v ? 'selected' : ''}>${name}</option>`)
          .join('')}</select></td>
      ${['r', 'z', 'weight'].map((k) => `<td><input type="number" aria-label="点 ${i + 1} ${k}" data-key="${k}" step="any" ${k === 'weight' ? 'min="0.000001"' : ''} required ${numericValue(p[k])}></td>`).join('')}
      <td><button aria-label="删除点 ${i + 1}">×</button></td></tr>`
      })
      .join('')
    draw()
  }
  const at = (e) => {
    const v = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse())
    return {
      r: Math.max(r0, Math.min(r1, (v.x - 198) / scale + (r0 + r1) / 2)),
      z: Math.max(z0, Math.min(z1, (298 - v.y) / scale + (z0 + z1) / 2)),
    }
  }
  svg.onpointerdown = (e) => {
    if (bulk) return
    const mark = e.target.closest('[data-point]')
    if (mark) {
      active = drag = Number(mark.dataset.point)
      svg.setPointerCapture(e.pointerId)
      draw()
      rowFor(active).scrollIntoView({ block: 'nearest' })
      return
    }
    const kind = el('.point-tools select').value
    const p = { ...at(e), kind, weight: kind === 'lcfs' ? 1 : 10 }
    snap(p)
    active = points.length
    const nodes = points.filter(isBoundaryPoint)
    if (isBoundaryPoint(p) && nodes.length >= 2) {
      const edges = nodes.map((a, i) => [xy(a), xy(nodes[(i + 1) % nodes.length]), points.indexOf(a) + 1])
      active = closest(p, edges).id
    }
    points.splice(active, 0, p)
    handles = new Set([...handles].map((i) => (i >= active ? i + 1 : i)))
    if (isBoundaryPoint(p)) handles.add(active)
    else el('#extraKnots').checked = true
    render()
    rowFor(active).scrollIntoView({ block: 'nearest' })
  }
  svg.onpointermove = (e) => {
    if (drag == null) return
    const p = points[drag]
    move(drag, at(e))
    snap(p)
    for (const k of ['r', 'z']) setNumericValue(rowFor(drag).querySelector('[data-key=' + k + ']'), p[k])
    draw()
  }
  svg.onlostpointercapture = () => {
    drag = null
  }
  tbody.onclick = (e) => {
    active = Number(e.target.closest('tr').dataset.index)
    if (e.target.closest('button')) {
      if (isBoundaryPoint(points[active]) && points.filter(isBoundaryPoint).length <= 4) return
      points.splice(active, 1)
      handles.delete(active)
      handles = new Set([...handles].map((i) => (i > active ? i - 1 : i)))
      if (handles.size < 4) handles = boundaryHandles(points)
      active = 0
      render()
    } else draw()
  }
  tbody.onchange = (e) => {
    active = Number(e.target.closest('tr').dataset.index)
    if (!e.target.reportValidity()) return
    const p = points[active]
    if (e.target.tagName === 'SELECT') {
      p.kind = e.target.value
      if (isBoundaryPoint(p)) handles.add(active)
      else {
        handles.delete(active)
        el('#extraKnots').checked = true
      }
      snap(p)
      render()
      return
    }
    const key = e.target.dataset.key
    const value = Number(e.target.dataset.exact)
    if (key === 'weight') p.weight = value
    else move(active, { [key]: value })
    snap(p)
    // 只有打击点吸附后可能同时改变 R 和 Z。正在编辑的数值要等失焦再由 numbers.js 缩写。
    if (p.kind === 'strike') {
      for (const k of ['r', 'z']) {
        const box = rowFor(active).querySelector('[data-key=' + k + ']')
        setNumericValue(box, p[k])
        if (box === e.target) box.value = box.dataset.exact
      }
    }
    draw()
  }

  el('#fromCase').onclick = () => load(engineering)
  el('#divertor').onclick = () => load(preset.controls)
  el('#divertor').title = preset.source
  el('#newD').onclick = () => {
    const p = work.plasma
    if (Math.abs(p.delta) >= 1) {
      message('工况的三角形变须大于 −1 且小于 1。')
      return
    }
    load(makeD({ r0: p.R0_m, z0: p.Z0_m, a: p.a_m, kappa: p.kappa, deltaTop: p.delta, deltaBottom: p.delta }))
  }
  el('#restoreDraft').onclick = () => {
    el('#syncShape').checked = false
    load(original)
  }
  el('#discard').onclick = () => dlg.close()
  el('#solveShape').onclick = () => {
    const visibleInputs = bulk ? el('#shapeInputs') : tbody
    if (![...visibleInputs.querySelectorAll('input')].every((input) => input.reportValidity())) return
    const curve = sampleBoundary(points)
    const { error } = checkBoundary(curve, [r0, r1, z0, z1], d.limiter)
    if (error) return message(error, true)
    // 求解器只接受一个 δ。用户选择同步时取实际轮廓的上下三角形变均值。
    // R₀ 还会改变剖面的 R/R₀ 权重，默认不跟随几何中心自动变动。
    if (el('#syncShape').checked) {
      const shape = describe(curve)
      Object.assign(work.plasma, {
        R0_m: shape.r0,
        Z0_m: shape.z0,
        a_m: shape.a,
        kappa: shape.kappa,
        delta: (shape.deltaTop + shape.deltaBottom) / 2,
      })
    }
    // 原工程边界未经修改时沿用完整采样，避免仅打开编辑器就改变求解边界和权重。
    if (JSON.stringify(points) === JSON.stringify(engineering)) delete q.controls
    else q.controls = points
    dlg.close()
    apply()
  }
  load(original)
}

// 迭代模式读取逐行 JSON。每个 frame 来自求解器，最后一行是供导出复算的完整结果。
export async function runDesign(input, show, signal) {
  const stream =
    (input.task === 'power' && (input.params.model === 'native' || input.params.loop !== 'fixed')) ||
    (input.task === 'ip' && input.params.evolution) ||
    ['greens', 'wall_flux'].includes(input.task) ||
    ((input.params.trace || input.params.target_betap != null) && ['free', 'fixed'].includes(input.task)) ||
    (input.task === 'field' && input.params.compare) ||
    (['shot', 'inverse'].includes(input.task) && input.params.source !== 'waveform')
  const response = await fetch(stream ? '/api/v1/iterate' : '/api/v1/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
    signal,
  })
  if (!stream || !response.ok) return response.json()
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending = ''
  while (true) {
    const { value, done } = await reader.read()
    if (done) throw Error('未收到最终平衡结果')
    const lines = (pending + value).split('\n')
    pending = lines.pop()
    for (const line of lines) {
      const data = JSON.parse(line)
      if (!data.frame) return data
      show(data.frame)
    }
  }
}
export function showFrame(host, machine, work, task, q, frame, bounds) {
  host.innerHTML =
    `<div class="top"><h2>第 ${frame.step} 轮</h2><small>${task === 'fixed' ? 'PF 待拟合' : '线圈电流固定'} · GS 残差 ${frame.gs.toExponential(2)}</small></div>` +
    crossSection(machine, work, task, q, {
      ...frame,
      bounds,
      controls: task === 'fixed' ? q.controls : undefined,
    })
  bindLayers(host, task)
}
export function playback(host, machine, work, task, q, r) {
  if (!r.frames?.length) return
  const controls = document.createElement('div')
  controls.className = 'playback'
  const final = host.innerHTML
  const view = document.createElement('div')
  view.className = 'frame-view'
  host.replaceChildren(view)
  view.innerHTML = final
  controls.innerHTML = `<button>播放迭代</button><input aria-label="迭代轮次" type="range" min="0" max="${r.frames.length}" value="${r.frames.length}"><span>最终结果</span><button class="link final-frame">回到结果</button>`
  host.prepend(controls)
  const slider = controls.querySelector('input'),
    btn = controls.querySelector('button')
  let timer
  const stop = () => {
    clearInterval(timer)
    timer = undefined
    btn.textContent = '播放迭代'
  }
  function display() {
    const frame = r.frames[Number(slider.value)]
    controls.querySelector('span').textContent = frame ? '第 ' + frame.step + ' 轮' : '最终结果'
    if (!frame) {
      view.innerHTML = final
      bindLayers(view, task)
      stop()
    } else
      showFrame(view, machine, work, task, q, { ...frame, boundary: frame.boundary || r.boundary }, r.bounds)
  }
  slider.oninput = () => {
    stop()
    display()
  }
  controls.querySelector('.final-frame').onclick = () => {
    slider.value = slider.max
    display()
  }
  btn.onclick = () => {
    if (timer) return stop()
    if (Number(slider.value) === r.frames.length) slider.value = 0
    display()
    btn.textContent = '暂停'
    timer = setInterval(() => {
      if (!controls.isConnected) return stop()
      slider.stepUp()
      display()
    }, 135)
  }
}

// 读自由边界解，在指定靶板上找 ψ=ψedge 的交点。板有厚度，报告与设计点最近的候选交点。
// 这项几何检查不能判断磁力线首先接触靶板的哪一侧。
export function compareTargets(d, targets, result) {
  if (!result.converged || !result.xpoints?.length) return []
  const [left, right, bottom, top] = result.bounds,
    [nr, nz] = result.grid
  const dr = (right - left) / (nr - 1),
    dz = (top - bottom) / (nz - 1)
  function value([r, z]) {
    if (r < left || r > right || z < bottom || z > top) return NaN
    const u = (r - left) / dr,
      v = (z - bottom) / dz
    const i = Math.min(nr - 2, Math.floor(u)),
      j = Math.min(nz - 2, Math.floor(v))
    const lerp = (k) => result.psi[k][i] * (1 - u + i) + result.psi[k][i + 1] * (u - i)
    return lerp(j) * (1 - v + j) + lerp(j + 1) * (v - j) - result.edgePsi
  }
  const plates = Object.values(d.divertor)
  const segs = plates.flatMap((line, j) => line.slice(1).map((v, i) => [line[i], v, j]))
  function hits(plate) {
    const found = []
    for (let i = 1; i < plate.length; i++) {
      const start = plate[i - 1],
        end = plate[i]
      const count = Math.max(1, Math.ceil(3 * Math.hypot((end[0] - start[0]) / dr, (end[1] - start[1]) / dz)))
      let a = start,
        fa = value(a)
      for (let n = 1; n <= count; n++) {
        const b = start.map((x, j) => x + ((end[j] - x) * n) / count),
          fb = value(b)
        if (fa * fb <= 0 && fa !== fb) found.push(a.map((x, j) => x + ((b[j] - x) * fa) / (fa - fb)))
        a = b
        fa = fb
      }
    }
    return found
  }
  return targets.map((p) => {
    // 自由边界结果只列出主分离面上的活动 X 点，不能用这些点替代次级 X 点。
    if (p.kind === 'secondary') return ['次级 X 点', fmt(p.r, 4) + ', ' + fmt(p.z, 4), '未判定', '—']
    const candidates = p.kind === 'x' ? result.xpoints : hits(plates[closest(p, segs).id] || [])
    const dist = ([r, z]) => Math.hypot(r - p.r, z - p.z)
    const hit = candidates
      .filter((v) => Math.sign(v[1] - result.axis[1]) === Math.sign(p.z - result.axis[1]))
      .sort((a, b) => dist(a) - dist(b))[0]
    return [
      p.kind === 'x' ? 'X 点' : '靶板交点',
      fmt(p.r, 4) + ', ' + fmt(p.z, 4),
      hit ? hit.map((n) => fmt(n, 4)).join(', ') : '未找到',
      hit ? fmt(1000 * dist(hit), 2) : '—',
    ]
  })
}
