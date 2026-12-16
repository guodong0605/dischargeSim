import { numericValue, setNumericValue } from './numbers.js'
// 电磁与涡流面板。界面只做单位换算，数值取自同一份计算结果。
// 例 fieldControls(machine,work.currents_A) 返回 kA 输入区，提交时仍以 A 为单位。
import { esc, fmt, blue, green, orange, ink, purple, chartAxes } from './plot.js'

export function fieldControls(machine, currents) {
  return (
    `<div class="coil-head"><b>线圈电流 <small>kA</small></b><button class="link" type="button" id="zero">全部归零</button></div>` +
    machine.coils
      .filter((c) => !machine.passive_coils?.includes(c.name))
      .map((c) => {
        const value = currents[c.name] / 1000,
          limit = c.max_A / 1000
        return `<div class="drive" data-name="${esc(c.name)}"><span>${esc(c.name)}</span>
    <input aria-label="${esc(c.name)} 滑动条" type="range" min="-${limit}" max="${limit}" step="0.1" value="${value}" style="--pos:${50 + (50 * value) / limit}%">
    <input aria-label="${esc(c.name)} 电流 kA" type="number" min="-${limit}" max="${limit}" required step="any" ${numericValue(value)}></div>`
      })
      .join('')
  )
}

// 数值框可输入更细的电流步长，滑块仅在实际拖动时量化至 0.1 kA。
export function bindDrives(form, currents, invalidate, run) {
  for (const row of form.querySelectorAll('.drive')) {
    const [slider, box] = row.querySelectorAll('input')
    row.oninput = (e) => {
      if (e.target === slider) setNumericValue(box, slider.valueAsNumber)
      else slider.value = box.value
      slider.style.setProperty('--pos', 50 + (50 * slider.value) / slider.max + '%')
      currents[row.dataset.name] = Number(e.target.value) * 1000
      invalidate()
    }
    row.onchange = () => {
      if (form.checkValidity()) run()
    }
  }
}

// 零场配置把固定电流、允许配对的电源和参与拟合的线圈分开。
// pairs 中只保留实际勾选的等流约束，兼容旧请求的全局 symmetric 开关。
export function nullOptions(machine, q, defaults) {
  if (q.groups) {
    q.enabled = [...Object.keys(q.fixed_A), ...q.groups.flat()]
    q.pairs = q.groups.filter((g) => g.length > 1)
    q.symmetric = true
    delete q.groups
  }
  const fixed = Object.keys(q.fixed_A)
  const allowed =
    machine.null_coils || machine.coils.map((c) => c.name).filter((n) => !machine.passive_coils?.includes(n))
  const names = allowed.filter((name) => !fixed.includes(name) && machine.coils.some((c) => c.name === name))
  const pairs = defaults.pairs.filter((pair) => pair.every((n) => names.includes(n)))
  q.enabled = [...fixed, ...names.filter((n) => q.enabled.includes(n))]
  q.pairs = q.symmetric
    ? pairs.filter((pair) => q.pairs.some((other) => pair.every((n) => other.includes(n))))
    : []
  q.symmetric = q.pairs.length > 0
  return { names, pairs }
}

export function coilChoices({ names, pairs }, q) {
  const symmetry = pairs
    .map(
      ([a, b], i) => `<label>${esc(a)} = ${esc(b)}
    <input type="checkbox" data-pair="${i}" ${q.pairs.some((pair) => pair.includes(a)) ? 'checked' : ''}></label>`,
    )
    .join('')
  const enabled = names
    .map(
      (name) => `<label>${esc(name)}
    <input type="checkbox" aria-label="启用 ${esc(name)}" data-enable="${esc(name)}" ${q.enabled.includes(name) ? 'checked' : ''}></label>`,
    )
    .join('')
  return {
    symmetry: `<div class="choices pairs">${symmetry}</div>`,
    enabled: `<div class="choices">${enabled}</div>`,
  }
}

export function toggleCoil(q, name, checked) {
  const enabled = new Set(q.enabled)
  const pair = q.pairs.find((g) => g.includes(name))
  for (const n of pair || [name]) checked ? enabled.add(n) : enabled.delete(n)
  q.enabled = [...enabled]
}

export function togglePair(q, pair, checked) {
  if (checked) {
    q.pairs.push(pair)
    if (pair.some((n) => q.enabled.includes(n))) toggleCoil(q, pair[0], true)
  } else q.pairs = q.pairs.filter((g) => !g.includes(pair[0]))
  q.symmetric = q.pairs.length > 0
}

const palette = [
  ink,
  blue,
  orange,
  green,
  purple,
  '#ba3659',
  '#018fb6',
  '#827738',
  '#4558ae',
  '#de7a99',
  '#477027',
  '#993e13',
  '#ab45a3',
  '#478dad',
  '#67615a',
]
const pretty = (v) => (v == null ? '缺测' : Number(v.toPrecision(5)).toString())
const scaled = (data, k) => data.map((x) => (x == null ? null : x * k))
const sourceTitle = {
  database: '数据库通道',
  raw: '原始电压计算',
  magfield: 'magfield.mat',
  archive: '本地归档',
  mds: 'MDSplus',
  waveform: '自定义波形',
}

const measurementColors = { raw: '#c64226', database: '#1558cf', magfield: '#007a65', archive: '#8347ae' }

// 复选框和曲线使用相同配色。不勾选时只计算静态线圈场。
export function fieldSources(selected) {
  function choice(name) {
    return `<label><input type="checkbox" data-field-source="${name}" style="accent-color:${measurementColors[name]}" ${selected.includes(name) ? 'checked' : ''}><i style="background:${measurementColors[name]}"></i>${sourceTitle[name]}</label>`
  }
  return `<div class="measurement-options">
    <div class="source-head">叠加实测曲线<button id="selectSources" type="button" class="link">全选三项</button></div>
    ${['raw', 'database', 'magfield'].map(choice).join('')}
    <details ${selected.includes('archive') ? 'open' : ''}><summary>其他来源</summary>${choice('archive')}</details>
  </div>`
}

// 使用图中的 G 和 Wb 做逐组统计。只有两路都有效的通道才参与，且不把理论线圈场算入实测差异。
function differenceTable(plots) {
  let rows = ''
  for (const plot of plots) {
    const ref = plot.referenceIndex
    if (ref == null) continue
    const baseline = plot.series[ref][2]
    for (const [j, [name, color, values]] of plot.series.entries()) {
      if (j === 0 || j === ref) continue
      let count = 0,
        sum = 0,
        peak = -1,
        channel = ''
      for (let i = 0; i < values.length; i++) {
        if (values[i] == null || baseline[i] == null) continue
        const delta = values[i] - baseline[i]
        sum += delta * delta
        count++
        if (Math.abs(delta) > peak) {
          peak = Math.abs(delta)
          channel = plot.labels[i].split(' · ')[0]
        }
      }
      if (count)
        rows += `<tr><td>${plot.quantity} (${plot.unit})</td><td style="color:${color}">${esc(name)}</td><td>${count}</td><td>${pretty(Math.sqrt(sum / count))}</td><td>${esc(channel)} · ${pretty(peak)}</td></tr>`
    }
  }
  if (!rows) return ''
  return `<details class="difference-table"><summary>查看各组差值和偏差最大通道</summary>
    <div><table><thead><tr><th>诊断</th><th>来源</th><th>有效数</th><th>Δ RMS</th><th>最大 |Δ|</th></tr></thead><tbody>${rows}</tbody></table></div>
  </details>`
}

export function fieldSourceSummary(r, plots) {
  const primary = r.experiment
  const items = Object.values(r.experiments || { [primary.source]: primary })
  const text = [
    `#${primary.shot} · ${fmt(primary.time_s * 1000)} ms`,
    `${primary.sampleCount} 点${primary.sampleCount > 1 ? '（' + primary.window_s.map((t) => fmt(t * 1000)).join(' 至 ') + ' ms）' : ''}`,
    '实测电流源 ' + sourceTitle[primary.source],
  ]
  if (primary.parameterVersion) text.push('Mag 版本 ' + primary.parameterVersion)
  if (items.every((item) => item.reused)) text.push('复用波形')
  const notes = []
  const local = items.filter((item) => item.snapshot)
  if (local.length)
    text.push(
      local.length === items.length
        ? '本地快照'
        : '快照 ' + local.map((item) => sourceTitle[item.source]).join('、'),
    )
  if (items.length > 1)
    text.push('Δ = 各来源 − ' + (primary.source === 'magfield' ? 'Mag' : sourceTitle[primary.source]))
  for (const item of items) {
    if (item.missing?.length) notes.push(sourceTitle[item.source] + ' 缺测 ' + item.missing.join('、'))
  }
  for (const [name, error] of Object.entries(r.sourceErrors || {}))
    notes.push(sourceTitle[name] + ' 未载入 · ' + error)
  return (
    '<div class="frame-source">' +
    esc(text.join(' · ')) +
    notes.map((n) => '<br><span class="warn">' + esc(n) + '</span>').join('') +
    differenceTable(plots) +
    '</div>'
  )
}

// 电磁响应与涡流使用相同的实测线圈电流图。保留装置表顺序及电源正负号。
export function coilPlot(machine, r, time, includePassive = false) {
  return {
    title: 'CS 与 PF 线圈电流',
    quantity: 'CS / PF',
    unit: 'kA',
    x: scaled(time, 1000),
    series: r.coilNames
      .map((name, j) => [
        name,
        palette[j % palette.length],
        scaled(
          r.coilTraces_A.map((a) => a[j]),
          0.001,
        ),
      ])
      .filter(([name]) => includePassive || !machine.passive_coils?.includes(name)),
  }
}

export function diagnosticPlots(machine, r, pickTime) {
  const plots = []
  if (r.experiment) {
    const e = r.experiment
    plots.push({ ...coilPlot(machine, e, e.coilTime_s), selected: e.time_s * 1000, pick: pickTime })
  }
  for (const [title, group] of [
    ['MPT 极向磁探针', 'MPT'],
    ['MPN 法向磁探针', 'MPN'],
    ['磁通环', 'FLUX'],
  ]) {
    const ids = group === 'FLUX' ? machine.loops : machine.probes.filter((v) => v.group === group)
    if (!ids.length) continue
    const order = ids.map((v) => r.names.indexOf(v.name))
    const values = (a) =>
      scaled(
        order.map((i) => a[i]),
        group === 'FLUX' ? 1 : 1e4,
      )
    const measurements = r.experiments || (r.experiment ? { [r.experiment.source]: r.experiment } : {})
    const active = Object.keys(measurementColors).filter((key) => measurements[key])
    const series = [['线圈计算', ink, values(r.signal)]]
    for (const key of active)
      series.push([sourceTitle[key], measurementColors[key], values(measurements[key].signal)])
    plots.push({
      title,
      unit: group === 'FLUX' ? 'Wb' : 'G',
      x: ids.map((_, i) => i + 1),
      quantity: group,
      labels: ids.map((v, j) =>
        [...new Set([v.name, ...active.map((key) => measurements[key].channels[order[j]])])].join(' · '),
      ),
      // 比较两份及以上实测数据时优先突出差异。线圈计算仍可点图例恢复。
      hidden: active.length > 1 ? [0] : [],
      dashes:
        active.length > 1
          ? [
              '',
              ...active.map((name) => ({ raw: '', database: '6 2', magfield: '3 2', archive: '7 3' })[name]),
            ]
          : [],
      referenceIndex: active.length > 1 ? active.indexOf(r.experiment.source) + 1 : undefined,
      series,
    })
  }
  if (!r.experiment) {
    // 只设置静态电流时按线圈名列点，不能把单个时刻画成一段实测时序。
    const names = machine.coils.map((c) => c.name).filter((n) => !machine.passive_coils?.includes(n))
    plots.push({
      title: 'CS 与 PF 设定电流',
      quantity: 'CS / PF',
      unit: 'kA',
      categories: true,
      labels: names,
      x: names.map((_, i) => i),
      series: [['设定值', blue, names.map((n) => r.currents_A[n] * 0.001)]],
    })
  }
  return plots
}

// 单帧磁诊断按测量类型分图。EFIT 输入只用于对照，保留点与降权信息可在悬停时核对。
export function inversePlots(machine, r) {
  const plots = []
  for (const [group, title] of [
    ['FLUX', '磁通环'],
    ['MPT', '极向磁探针'],
    ['MPN', '法向磁探针'],
  ]) {
    const sensors = group === 'FLUX' ? machine.loops : machine.probes.filter((v) => v.group === group)
    const ids = sensors.map((v) => r.names.indexOf(v.name))
    const values = (arr) =>
      scaled(
        ids.map((i) => arr[i]),
        group === 'FLUX' ? 1 : 1e4,
      )
    const series = [
      ['实测', ink, values(r.measured)],
      [r.converged ? '反演' : '初值拟合', '#d53439', values(r.predicted)],
    ]
    if (r.background) series.push([r.compensated ? '线圈 + 涡流' : '线圈', green, values(r.background)])
    if (r.reference?.input) series.push(['EFIT 输入', blue, values(r.reference.input)])
    plots.push({
      title: `${group} ${title} · ${ids.length} 路`,
      centeredTitle: true,
      quantity: group,
      unit: group === 'FLUX' ? 'Wb' : 'G',
      x: ids.map((_, j) => j + 1),
      series,
      labels: ids.map((i) =>
        [
          r.names[i],
          r.channels?.[i],
          r.measured[i] == null ? '缺测' : r.holdout[i] ? '留出' : '权重 ' + pretty(r.fitWeight[i]),
        ]
          .filter(Boolean)
          .join(' · '),
      ),
    })
  }
  return plots
}

export function shotPlots(machine, r) {
  const ka = (a) => scaled(a, 0.001)
  const x = scaled(r.time_s, 1000)
  const probe = machine.probes.some((v) => v.name === r.sensor)
  const magnetic = (a) => scaled(a, probe ? 1e4 : 1)
  return [
    { title: '等离子体电流 Ip', quantity: 'Ip', unit: 'kA', x, series: [['实测 Ip', blue, ka(r.ip_A)]] },
    coilPlot(machine, r, r.time_s),
    {
      title: '净环向涡流',
      quantity: 'Ieddy',
      unit: 'kA',
      x,
      excluded: r.exclude_s,
      series: [
        ['实测 ieddy', ink, ka(r.measuredNet_A)],
        ['模型', orange, ka(r.net_A)],
      ],
    },
    {
      title: r.sensor + ' 磁诊断补偿',
      quantity: r.sensor,
      unit: probe ? 'G' : 'Wb',
      x,
      series: [
        ['实测', ink, magnetic(r.measured)],
        ['直达', green, magnetic(r.direct)],
        ['补偿后', blue, magnetic(r.clean)],
        ['壁响应', orange, magnetic(r.wall)],
      ],
    },
  ]
}

export function sourceText(r) {
  const frame = r.experiment || r
  return (
    (sourceTitle[frame.source] || '') +
    (r.experiment
      ? ' · #' +
        frame.shot +
        ' · ' +
        fmt(frame.time_s * 1000) +
        ' ms · ' +
        frame.sampleCount +
        ' 点（' +
        frame.window_s.map((t) => fmt(t * 1000)).join(' 至 ') +
        ' ms）' +
        (frame.reused ? ' · 复用波形' : '')
      : '')
  )
}

// 每个图独立缩放。时间轴沿用 ms；例如剖面可传 xLabel: '归一化磁通'，横坐标保留原值。
export function mountPlots(host, plots, selected, pick) {
  host.replaceChildren()
  return plots.map((plot) => {
    const box = document.createElement('div')
    host.append(box)
    return drawChart(box, plot, plot.selected ?? selected, plot.pick ?? pick)
  })
}

// 线样直接取曲线的颜色和虚线长度。图例仍使用按钮，可用鼠标或键盘开关。
function legendButton([name, color], j, dash) {
  let sample = color
  if (dash && dash !== 'none') {
    const [on, off = on] = String(dash).split(/[ ,]+/).map(Number)
    sample = `repeating-linear-gradient(to right, ${color} 0 ${on}px, transparent ${on}px ${on + off}px)`
  }
  return `<button type="button" data-line="${j}" style="--sample:${sample}" title="显示或隐藏${esc(name)}">${esc(name)}</button>`
}

// 刻度间距取 1、2、2.5、5 等易读数，图形缩放后按实际可用像素重新计算。
function tickStep(range, intervals) {
  const raw = range / Math.max(1, intervals)
  const order = 10 ** Math.floor(Math.log10(raw))
  const scaled = raw / order
  const nice = scaled < 1.5 ? 1 : scaled < 2.25 ? 2 : scaled < 3.75 ? 2.5 : scaled < 7.5 ? 5 : 10
  return nice * order
}

function numericTicks(lo, hi, intervals) {
  const step = tickStep(hi - lo, intervals)
  const first = Math.ceil(lo / step - 1e-9)
  const last = Math.floor(hi / step + 1e-9)
  return Array.from({ length: last - first + 1 }, (_, i) => (first + i) * step)
}

function limits(series, hidden, first, last) {
  let lo = Infinity,
    hi = -Infinity
  series.forEach(([, , values], j) => {
    if (hidden.has(j)) return
    for (let i = first; i <= last; i++) {
      if (!Number.isFinite(values[i])) continue
      lo = Math.min(lo, values[i])
      hi = Math.max(hi, values[i])
    }
  })
  if (!Number.isFinite(lo)) return { lo: -1, hi: 1, missing: true }
  if (lo === hi) {
    const half = (Math.abs(hi) || 1) / 2
    lo -= half
    hi += half
  }
  return { lo, hi, missing: false }
}

function drawChart(box, plot, selected, pick, expanded = false, hidden = new Set(plot.hidden)) {
  const { title, unit, x, labels, series } = plot
  const xLabel = plot.xLabel ?? (plot.categories ? 'Coil' : labels ? 'Channel' : 'Time (ms)')
  const yLabel = plot.yLabel ?? (unit ? plot.quantity + ' (' + unit + ')' : plot.quantity)
  const xValue = (v) => (plot.xLabel ? xLabel + ' ' + pretty(v) : fmt(v, 3) + ' ms')
  const button = expanded ? '退出全屏' : '全屏'
  box.className = plot.centeredTitle ? 'trace centered-title' : 'trace'
  box.innerHTML = `<div class="pair"><h3>${esc(title)}</h3>
    <button class="expand" aria-label="${esc(title)}${button}" title="${button}">${expanded ? '✕ 退出全屏' : '⛶ 全屏'}</button></div>
    <div class="canvas"><svg role="group" aria-label="${esc(title)}" class="chart">
      <g class="drawing"></g><g class="cursor"></g>
      <foreignObject class="chart-key" x="0" y="0" width="1" height="1">
        <div xmlns="http://www.w3.org/1999/xhtml" class="trace-key" role="group" aria-label="图例">
        ${series.map((row, j) => legendButton(row, j, plot.dashes?.[j])).join('')}</div>
      </foreignObject>
    </svg><div class="readout" hidden></div></div>`
  const svg = box.querySelector('.chart'),
    tip = box.querySelector('.readout'),
    key = box.querySelector('.chart-key'),
    legend = box.querySelector('.trace-key'),
    cursor = box.querySelector('.cursor')
  const fontSize = expanded ? 16 : 13
  const ctx = document.createElement('canvas').getContext('2d')
  ctx.font = `${fontSize}px "Times New Roman", serif`
  const width = (text) => Math.ceil(ctx.measureText(text).width)
  box.querySelector('.expand').onclick = () => {
    if (expanded) return box.close()
    const dialog = document.createElement('dialog')
    document.body.append(dialog)
    dialog.onclose = () => {
      dialog.remove()
      if (box.isConnected) paint()
    }
    dialog.showModal()
    drawChart(dialog, plot, selected, pick, true, hidden)
  }
  let first = 0,
    last = x.length - 1,
    pinned = false
  let W, H, L, R, dataTop, bottom, Y
  const top = selected == null ? 7 : expanded ? 25 : 19
  const xPixel = (v) =>
    first === last ? (L + R) / 2 : L + ((R - L) * (v - x[first])) / (x[last] - x[first] || 1)
  const X = (i) => xPixel(x[i])
  function nearest(v) {
    let a = first,
      b = last
    while (a < b) {
      const m = (a + b) >> 1
      if (v > (x[m] + x[m + 1]) / 2) a = m + 1
      else b = m
    }
    return a
  }
  const indexAt = (e) => {
    const point = new DOMPoint(e.clientX, e.clientY).matrixTransform(svg.getScreenCTM().inverse())
    return nearest(x[first] + ((point.x - L) / (R - L)) * (x[last] - x[first]))
  }
  const line = (x1, y1, x2, y2, color = 'black') =>
    `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${color}"/>`
  const label = (a, b, text, anchor = 'middle') =>
    `<text x="${a}" y="${b}" text-anchor="${anchor}" font-size="${fontSize}">${esc(text)}</text>`
  const xTick = (i) => (plot.categories ? labels[i] : pretty(x[i]))

  // 优先标首末点和时序节点。通道与线圈只标真实点位，窄屏时跳过会挤在一起的刻度。
  function horizontalAxis() {
    let s = ''
    const ticks = []
    function add(u, text) {
      for (const [a, t] of ticks) if (Math.abs(u - a) < (width(text) + width(t)) / 2 + 8) return
      ticks.push([u, text])
    }
    if (labels || plot.integerX || plot.nodes || first === last) {
      add(X(first), xTick(first))
      add(X(last), xTick(last))
    }
    if (plot.categories) {
      for (let i = first + 1; i < last; i++) add(X(i), xTick(i))
    } else if (plot.nodes) {
      for (const value of plot.nodes) {
        if (value < x[first] || value > x[last]) continue
        const i = nearest(value)
        s += line(X(i), dataTop, X(i), bottom, '#d8d8d8')
        add(X(i), xTick(i))
      }
    } else if (labels || plot.integerX) {
      const count = Math.floor((R - L) / (expanded ? 52 : 44))
      const interval = tickStep(x[last] - x[first] || 1, count)
      const step = interval === 2.5 ? 5 : Math.max(1, Math.ceil(interval))
      for (let i = first + 1; i < last; i++) if (x[i] % step === 0) add(X(i), xTick(i))
    } else if (x[last] > x[first]) {
      // 连续横轴按物理量取整刻度，悬停时仍取离鼠标最近的真实采样点。
      const count = Math.max(3, (R - L) / (expanded ? 90 : 62))
      for (const v of numericTicks(x[first], x[last], count)) add(xPixel(v), pretty(v))
    }
    for (const [a, text] of ticks)
      s +=
        label(a, bottom + (expanded ? 21 : 15), text) +
        line(a, bottom, a, bottom - 4) +
        line(a, top, a, top + 4)
    return s
  }

  function paint() {
    // 直接以容器实际像素为 SVG 坐标，不拉伸字体，也不在两侧补空白。
    W = svg.clientWidth
    H = svg.clientHeight
    if (!W || !H) return
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`)
    pinned = false
    tip.hidden = true
    cursor.innerHTML = ''
    for (const btn of legend.children) btn.setAttribute('aria-pressed', !hidden.has(Number(btn.dataset.line)))
    // 对数轴保留原始残差用于读数。零残差在图上落到 10⁻¹² 的显示下限。
    const scaleY = plot.logY ? (v) => Math.log10(Math.max(v, 1e-12)) : (v) => v
    const displayed = plot.logY
      ? series.map(([name, color, data]) => [
          name,
          color,
          data.map((v) => (Number.isFinite(v) ? scaleY(v) : null)),
        ])
      : series
    const { lo, hi, missing } = limits(displayed, hidden, first, last)
    const tickText = (v) => (plot.logY ? pretty(10 ** v) : pretty(v))
    bottom = H - (expanded ? 56 : 40)
    // 按刻度文本留出左边距。顶部给图例留出换行所需的实际高度，最大数据点仍在其下方。
    // 反演页同时显示四张图，短纵轴上给刻度文字留出一行以上的距离。
    const yTicks = (h) => {
      let ticks = numericTicks(lo, hi, Math.max(3.2, h / (expanded ? 60 : 22)))
      if (ticks.length > 3 && ((ticks[1] - ticks[0]) * h) / (hi - lo) < fontSize + 2) {
        const zero = Math.max(0, ticks.indexOf(0))
        ticks = ticks.filter((_, i) => (i - zero) % 2 === 0)
      }
      return ticks
    }
    const tickWidth = Math.max(width('-00'), ...yTicks(bottom - top - 37).map((v) => width(tickText(v))))
    L = (expanded ? 46 : 32) + tickWidth
    R = W - Math.max(9, Math.ceil(width(xTick(last)) / 2) + 3)
    key.setAttribute('x', L + 6)
    key.setAttribute('y', top + 5)
    key.setAttribute('width', R - L - 12)
    key.setAttribute('height', legend.offsetHeight)
    dataTop = top + legend.offsetHeight + 11
    const height = bottom - dataTop - 6
    const position = (v) => bottom - 6 - (height * (v - lo)) / (hi - lo)
    Y = (v) => position(scaleY(v))
    let s = ''
    for (const v of yTicks(height)) {
      const y = position(v)
      s +=
        line(L, y, R, y, v === 0 ? '#c7c7c7' : '#ebebeb') +
        line(L, y, L + 4, y) +
        line(R - 4, y, R, y) +
        label(L - 6, y + fontSize / 3, tickText(v), 'end')
    }
    if (plot.ec && x[first] < 0 && x[last] > -200) {
      const start = xPixel(Math.max(x[first], -200)),
        end = xPixel(Math.min(x[last], 0))
      s += `<rect x="${start}" y="${dataTop}" width="${end - start}" height="${bottom - dataTop}" fill="#e7f2ff" opacity=".74"/>`
      if (end - start > 22) s += label((start + end) / 2, dataTop + fontSize, 'EC')
    }
    for (const [a, b] of plot.excluded || []) {
      if (a * 1000 > x[last] || b * 1000 < x[first]) continue
      const start = X(nearest(a * 1000)),
        end = X(nearest(b * 1000))
      s += `<rect x="${start}" y="${dataTop}" width="${end - start}" height="${bottom - dataTop}" fill="#e07a25" opacity=".09"/>`
    }
    s += horizontalAxis()
    s += chartAxes(L, top, R, bottom, xLabel, yLabel, expanded)
    if (plot.axisR != null && x[first] <= plot.axisR && plot.axisR <= x[last]) {
      const axis = xPixel(plot.axisR)
      s += `<line x1="${axis}" x2="${axis}" y1="${dataTop}" y2="${bottom}" stroke="#728ba6" stroke-dasharray="4 4"><title>磁轴 R = ${pretty(plot.axisR)} m</title></line>`
    }
    for (const [j, [, color, values]] of series.entries()) {
      if (hidden.has(j)) continue
      let path = '',
        pen = 'M',
        dots = ''
      for (let i = first; i <= last; i++) {
        if (!Number.isFinite(values[i])) {
          pen = 'M'
          continue
        }
        const a = X(i).toFixed(2),
          b = Y(values[i]).toFixed(2)
        path += pen + a + ' ' + b
        pen = 'L'
        if (labels || last - first < 100 || plot.nodes?.includes(x[i]))
          dots += `<circle cx="${a}" cy="${b}" r="${expanded ? 2.9 : 1.85}" fill="${color}"/>`
      }
      s +=
        `<path stroke="${color}" stroke-dasharray="${plot.dashes?.[j] || 'none'}" fill="none" stroke-width="${plot.emphasize === j ? (expanded ? 3.3 : 2.6) : expanded ? 2 : 1.55}" stroke-linejoin="round" d="${path}"/>` +
        dots
    }
    if (missing) s += label((L + R) / 2, (dataTop + bottom) / 2, '无可显示数据')
    svg.querySelector('.drawing').innerHTML = s
    drawMarker()
  }

  // 时序回放只移动参考线，保留图例、缩放和全部线圈路径。
  function drawMarker() {
    svg.querySelector('.reference')?.remove()
    if (W && H && selected != null && selected >= x[first] && selected <= x[last]) {
      const mark = xPixel(selected)
      const text = xValue(selected),
        pad = width(text) / 2
      const marker = `<g class="reference">${line(mark, dataTop, mark, bottom, '#b04237')}${label(Math.min(R - pad, Math.max(L + pad, mark)), top - 5, text)}</g>`
      svg.querySelector('.drawing').insertAdjacentHTML('beforeend', marker)
    }
  }

  function inspect(e) {
    const i = indexAt(e),
      a = X(i)
    const title = plot.categories ? labels[i] : labels ? '序号 ' + x[i] + ' · ' + labels[i] : xValue(x[i])
    let html = `<b>${esc(title)}</b>`
    let marks = line(a, dataTop, a, bottom, '#7c8ca1')
    series.forEach(([name, color, values], j) => {
      if (hidden.has(j)) return
      const v = values[i]
      const ref = plot.referenceIndex
      const baseline = ref == null ? null : series[ref][2][i]
      const delta =
        baseline != null && v != null && j > 0 && j !== ref && !hidden.has(ref)
          ? '　Δ ' + pretty(v - baseline)
          : ''
      html += `<div><span style="color:${color}">${esc(name)}</span> ${pretty(v)} ${esc(unit || '')}${delta}</div>`
      if (v != null) marks += `<circle cx="${a}" cy="${Y(v)}" r="3.5" fill="${color}" stroke="white"/>`
    })
    cursor.innerHTML = marks
    tip.innerHTML = html
    tip.hidden = false
    tip.style.left =
      Math.max(0, Math.min(W - tip.offsetWidth, a + (a > W / 2 ? -tip.offsetWidth - 10 : 10))) + 'px'
    tip.style.top = Math.max(0, Math.min(dataTop, H - tip.offsetHeight)) + 'px'
    return i
  }

  function leaveData() {
    if (!pinned) {
      tip.hidden = true
      cursor.innerHTML = ''
    }
  }
  // 图例在 SVG 内，点击时只切换曲线，不触发下方的选时与重算。
  key.onclick = (e) => {
    e.stopPropagation()
    const btn = e.target.closest('button')
    if (!btn) return
    const j = Number(btn.dataset.line)
    if (hidden.has(j)) hidden.delete(j)
    else hidden.add(j)
    paint()
  }
  key.ondblclick = (e) => e.stopPropagation()
  svg.onpointermove = (e) => {
    if (key.contains(e.target)) leaveData()
    else if (!pinned) inspect(e)
  }
  svg.onpointerleave = leaveData
  svg.onclick = (e) => {
    const i = inspect(e)
    if (pick) {
      selected = x[i]
      paint()
      pick(plot.xLabel ? selected : selected / 1000)
    } else pinned = !pinned
  }
  svg.ondblclick = () => {
    first = 0
    last = x.length - 1
    paint()
  }
  if (expanded)
    svg.addEventListener(
      'wheel',
      (e) => {
        e.preventDefault()
        const i = indexAt(e)
        const span = Math.min(
          x.length - 1,
          Math.max(4, Math.round((last - first) * (e.deltaY > 0 ? 1.4 : 0.7))),
        )
        first = Math.max(
          0,
          Math.min(x.length - 1 - span, Math.round(i - ((i - first) * span) / (last - first || 1))),
        )
        last = first + span
        paint()
      },
      { passive: false },
    )
  paint()
  const resize = new ResizeObserver(() => {
    if (!box.isConnected) resize.disconnect()
    else if (W !== svg.clientWidth || H !== svg.clientHeight) paint()
  })
  resize.observe(svg)
  // 滑动剖面参数时只更新曲线数据，保留图例的显隐、缩放范围和当前图表节点。
  return (values, time) => {
    if (time != null) selected = time
    if (!values) return drawMarker()
    series.forEach((row, j) => {
      row[2] = values[j]
    })
    paint()
  }
}
