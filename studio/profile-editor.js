// 固定与自由边界共用的电流剖面编辑器。示例见 app.js 中的 mountProfileEditor。
// 输入为当前等离子体参数、最近一次 GS 结果和通知工作台失效的回调。
// 拖动时只预览。松手或按“重算平衡”后才更新磁轴、LCFS 和拟合电流。
import { fmt, esc } from './plot.js'
import { mountPlots } from './panels.js'
import { numericValue, setNumericValue } from './numbers.js'
import { previewProfile } from './profile-model.js'

const inputs = [
  ['betap', '极向比压 βₚ', '拖动时按当前磁面估计 f，重算时调节 f 使 βₚ 接近目标。'],
  ['fp_ratio', '压强项权重 f', '0 ≤ f ≤ 1。增大 f 提高 Rp′ 的占比。总电流不变，两项按同一系数归一化。'],
  ['alpha_p', 'p′ 内幂 αₚ', 'αₚ > 0。增大时压强梯度的平坦区向外扩展。'],
  ['beta_p', 'p′ 外幂 bₚ', 'bₚ > 0。增大时压强梯度在边缘衰减更快。这个外幂与极向比压 βₚ 含义不同。'],
  ['alpha_f', 'FF′ 内幂 αꜰ', 'αꜰ > 0。增大时环向场函数项的平坦区向外扩展。'],
  ['beta_f', 'FF′ 外幂 bꜰ', 'bꜰ > 0。增大时环向场函数项在边缘衰减更快。'],
]
let preferredView = 'current'
let solveOnRelease = true
const red = '#c83b52',
  teal = '#007c76'
const x = Array.from({ length: 101 }, (_, i) => i / 100)

function plotData(view, a, radial, axis) {
  if (view === 'current') {
    const convert = (arr) => arr.map((v) => v * 1e-6)
    return {
      title: '磁轴水平截面 · Z = ' + fmt(radial.z_m, 4) + ' m',
      x: radial.r_m,
      xLabel: 'R (m)',
      quantity: 'Jφ',
      unit: 'MA/m²',
      axisR: axis,
      emphasize: 0,
      series: [
        ['总 Jφ', '#1755bf', convert(radial.total_A_m2)],
        ['压强项 Rp′', red, convert(radial.pressure_A_m2)],
        ['环向场项 FF′/(μ₀R)', teal, convert(radial.toroidal_A_m2)],
      ],
      dashes: ['', '7 3', '3 2'],
    }
  }
  const shape = (weight, alpha, beta) => x.map((u) => weight * (1 - u ** alpha) ** beta)
  return {
    title: 'p′ 与 FF′ · 归一化剖面',
    x,
    xLabel: 'ψN',
    yLabel: 'P, T',
    series: [
      ['P · p′ 项', red, shape(a.fp_ratio, a.alpha_p, a.beta_p)],
      ['T · FF′ 项', teal, shape(1 - a.fp_ratio, a.alpha_f, a.beta_f)],
    ],
    dashes: ['', '6 4'],
  }
}

function row([key, label, hint], a) {
  const weight = key === 'fp_ratio' || key === 'betap'
  const v = key === 'betap' ? 0 : a[key]
  return `<div data-profile="${key}" title="${esc(hint)}">
    <label for="profile-${key}">${label}</label>
    <input type="range" aria-label="${label}滑块" min="${weight ? 0 : 0.05}" max="${weight ? 1 : Math.max(10, v)}"
      step="${weight ? 0.001 : 0.05}" value="${v}">
    <input type="number" required step="any" form="controls" id="profile-${key}" ${weight ? 'min="0" max="1"' : ''} ${numericValue(v)}>
  </div>`
}

// 仅在已有自洽解时展示带单位的导数，避免把冻结磁面的估算值当作新平衡。
function absoluteProfiles(host, curves) {
  if (!curves) return
  host.innerHTML = `<summary>绝对剖面 · C = ${fmt(curves.amplitude_A_m2 / 1e6, 4)} MA/m²</summary>
    <p>两项电流积分分别为 ${fmt(curves.IpPressure_A / 1000, 2)} 和 ${fmt(curves.IpToroidal_A / 1000, 2)} kA。C 由总电流约束确定。</p>
    <div class="absolute-plots"></div>`
  host.ontoggle = () => {
    const charts = host.querySelector('.absolute-plots')
    if (!host.open || charts.children.length) return
    mountPlots(charts, [
      {
        x,
        xLabel: 'ψN',
        title: '压强梯度 p′',
        unit: 'Pa/(Wb/rad)',
        yLabel: 'p′ [Pa/(Wb/rad)]',
        series: [['p′', red, curves.pPrime_Pa_per_Wb_rad]],
      },
      {
        x,
        xLabel: 'ψN',
        title: '环向场函数 FF′',
        unit: 'T² m²/(Wb/rad)',
        yLabel: 'FF′ [T² m²/(Wb/rad)]',
        series: [['FF′', teal, curves.FFPrime_T2m2_per_Wb_rad]],
      },
    ])
  }
}

// 电流重心取二维电流矩。轴位移是磁轴相对本轮 LCFS 中心的差，另列显示相对参照的变化。
function displacement(host, result, model, reference, dirty, task) {
  const now = result.profiles,
    prior = reference?.profiles
  const [r, z] = model.currentCentroid_m
  const rows = [
    ['电流重心', r, prior?.currentCentroid_m[0]],
    ['磁轴', result.axis[0], reference?.axis[0]],
    ['LCFS 中心', now.lcfsCenterR_m, prior?.lcfsCenterR_m],
  ]
  const signed = (v) => (v > 0.005 ? '+' : '') + fmt(v, 2)
  const boxes = rows.map(([label, value, old], i) => {
    const delta = old == null ? '' : dirty && i > 0 ? '磁面未更新' : signed(1000 * (value - old)) + ' mm'
    return `<div><span>${label} R</span><b>${fmt(value, 4)} m</b><small>${delta}</small></div>`
  })
  const changed = reference && reference.type !== result.type && task === 'free'
  host.innerHTML = `<div class="radius-summary">${boxes.join('')}</div>
    <p>参照 βₚ ${fmt(prior?.betap, 4)} · ${dirty ? '预览' : '本轮'} βₚ ${fmt(model.betap, 4)} · 轴位移 ${signed(now.axisShift_m * 1000)} mm${changed ? ' · 位形已变化' : ''}</p>`
  const marker = document.querySelector('#center [data-layer="centroid"]')
  if (marker) {
    const { scale, left, zero } = marker.dataset
    marker.setAttribute(
      'transform',
      'translate(' + (Number(left) + r * scale) + ',' + (Number(zero) - z * scale) + ')',
    )
    marker.querySelector('title').textContent = (dirty ? '预览' : '') + '电流重心 R = ' + fmt(r, 5) + ' m'
  }
}

export function profileView(host, plasma, result, reference, task, onEdit, resetReference) {
  const a = plasma.profile
  const previous = { ...a }
  const get = (selector) => host.querySelector(selector)
  host.innerHTML = `<div class="profile-bar">
    <div role="group" aria-label="剖面纵坐标"><button type="button" data-view="current">电流密度 Jφ</button><button type="button" data-view="terms">p′ 与 FF′</button></div>
    <span class="profile-state"></span></div>
    <div class="profile-plot"></div>
    <div class="profile-summary"></div>
    <div class="profile-offsets"></div>
    <div class="profile-tuning">${inputs.map((item) => row(item, a)).join('')}</div>
    <p class="slider-hint"></p>
    <div class="profile-actions">
      <label><input type="checkbox" id="autoGS" ${solveOnRelease ? 'checked' : ''}>松手重算</label>
      <button type="button" class="link" id="setBaseline">设为参照</button>
      <button type="button" class="link" id="restoreProfile">还原剖面</button>
      <button type="submit" form="controls" id="solveProfile">重算平衡</button>
    </div>
    <details class="profile-help"><summary>参数范围与 βₚ 的计算</summary>
    <p>正位移表示向大 R 方向移动。重心按 ∑RJφ / ∑Jφ 计算，LCFS 中心取 (Rmin + Rmax) / 2。表中变化量相对参照，轴位移取本轮磁轴半径减本轮 LCFS 中心半径。</p>
    <p>${task === 'fixed' ? '固定边界保持目标轮廓，重算时重新拟合 PF 电流。' : '自由边界保持给定线圈电流，重算后可与参照 LCFS 比较。'}拖动时固定上次磁面，只预览电流重心和剖面。</p>
    <p>竖虚线为磁轴。参照 Jφ 取参照解自身的磁轴高度。Jφ = Rp′ + FF′/(μ₀R)，F = RBφ。在同一磁面上，R 越大，压强项的几何权重越大，环向场项的几何权重越小。</p>
    <p>ψₙ 从磁轴 0 到边界 1。P = f (1 − ψₙ<sup>αₚ</sup>)<sup>bₚ</sup>，T = (1 − f) (1 − ψₙ<sup>αꜰ</sup>)<sup>bꜰ</sup>。图中 P = R₀ p′/C，T = FF′/(μ₀R₀C)。</p>
    <p>βₚ = 2μ₀〈p〉ᵥ / Bₚₐ²，Bₚₐ = μ₀|Ip| / L。L 为闭合 LCFS 的周长。取边界压强为零，沿磁通积分 p′ 得到压强，再按体积平均。</p>
    <p>单独调 βₚ 时，先用上次磁面估计 f，滑块上限对应 f = 1。重算时最多求解 6 次，βₚ 的绝对偏差不超过 0.001 算达标。若改变 f 或指数，直接使用新参数，βₚ 由平衡决定。</p>
    <p>四个幂指数必须大于 0。滑块常用范围为 0.05 至 10，也可在数值框输入其他正值。</p>
    ${inputs
      .slice(1)
      .map((item) => ' <p>' + esc(item[1]) + '　' + esc(item[2]) + '</p>')
      .join('')}
    </details><details id="absoluteProfiles"></details>`
  const rows = {}
  for (const [key, , hint] of inputs) {
    const el = get('[data-profile="' + key + '"]')
    rows[key] = {
      slider: el.querySelector('input[type=range]'),
      box: el.querySelector('input[type=number]'),
      hint,
    }
  }
  const beta = rows.betap,
    chart = get('.profile-plot'),
    state = get('.profile-state')
  const summary = get('.profile-summary'),
    help = get('.slider-hint')
  const absolute = get('#absoluteProfiles')
  absoluteProfiles(absolute, result?.profiles)
  let base = result,
    model,
    dirty = false,
    plotted = '',
    updateChart
  function sync(key, v, keepNumber = false) {
    const { slider, box } = rows[key]
    if (key !== 'fp_ratio' && key !== 'betap') {
      slider.min = Math.min(0.05, v)
      slider.max = Math.max(10, v)
    }
    slider.value = v
    if (!keepNumber) {
      box.setCustomValidity('')
      setNumericValue(box, v)
    }
  }
  function explain(key) {
    const range = key === 'betap' && model ? '滑块范围 0 至 ' + fmt(model.betaMax, 4) + '。' : ''
    help.textContent = range + rows[key].hint
  }
  function draw() {
    const view = model ? preferredView : 'terms'
    for (const button of host.querySelectorAll('[data-view]')) {
      button.disabled = button.dataset.view === 'current' && !model
      button.setAttribute('aria-pressed', button.dataset.view === view)
    }
    const radial = dirty ? model?.radial : base?.profiles?.radial
    const plot = plotData(view, a, radial, base?.axis?.[0])
    // 与参照解同时显示两条总电流密度曲线。横轴来自同一套装置网格。
    if (view === 'current' && reference && reference !== result) {
      plot.series.push(['参照 Jφ', '#95611c', reference.profiles.radial.total_A_m2.map((v) => v * 1e-6)])
      plot.dashes.push('8 4')
    }
    if (view !== plotted) {
      ;[updateChart] = mountPlots(chart, [plot])
      plotted = view
    } else updateChart(plot.series.map((row) => row[2]))
  }

  function refresh(key = 'betap', keepNumber = false) {
    model = previewProfile(base, plasma)
    beta.slider.disabled = beta.box.disabled = !model
    get('#restoreProfile').disabled = !dirty
    get('#setBaseline').disabled = dirty || !model || reference === result
    get('.profile-offsets').hidden = !model
    absolute.hidden = dirty || !model
    state.className = 'profile-state ' + (dirty || !model ? 'warn' : 'good')
    state.textContent = !model ? '待求解' : dirty ? '沿用上次磁面 · 预览' : 'GS 收敛解'
    if (!dirty && result?.betaFit) {
      const fit = result.betaFit
      state.textContent = 'βₚ 目标 ' + fmt(fit.target, 4) + (fit.matched ? ' · 已达到' : ' · 未达到')
      if (!fit.matched) state.className = 'profile-state warn'
    }
    if (model) {
      const value = dirty ? model : base.profiles
      displacement(get('.profile-offsets'), base, value, reference, dirty, task)
      beta.slider.max = model.betaMax
      // 显示两位有效数字时上限可能向上取整，输入时按未舍入的实际范围校验。
      beta.box.removeAttribute('max')
      beta.slider.step = 'any'
      sync('betap', Math.min(model.betaMax, value.betap), key === 'betap' && keepNumber)
      summary.innerHTML = `<span>〈p〉ᵥ <b>${fmt(value.meanPressure_Pa / 1000, 2)}</b> kPa</span>
        <span>压强项 <b>${fmt(value.IpPressure_A / 1000, 2)}</b> kA</span>
        <span>环向场项 <b>${fmt(value.IpToroidal_A / 1000, 2)}</b> kA</span>`
    } else {
      beta.box.value = ''
      beta.slider.value = 0
      summary.textContent = '当前没有可用的收敛磁面。可先调归一化剖面，重算平衡后查看 Jφ 和 βₚ。'
    }
    explain(model ? key : key === 'betap' ? 'fp_ratio' : key)
    draw()
  }

  get('#setBaseline').onclick = resetReference
  get('#autoGS').onchange = (e) => {
    solveOnRelease = e.target.checked
  }
  for (const button of host.querySelectorAll('[data-view]'))
    button.onclick = () => {
      preferredView = button.dataset.view
      draw()
    }
  for (const [key, { slider, box }] of Object.entries(rows)) {
    slider.onfocus = box.onfocus = () => explain(key)
    slider.onchange = () => {
      if (solveOnRelease && dirty && !document.getElementById('run').disabled)
        document.getElementById('controls').requestSubmit()
    }
    slider.oninput = box.oninput = (event) => {
      const input = event.target
      const v = input.valueAsNumber
      dirty = true
      get('#setBaseline').disabled = true
      onEdit(key === 'betap' && Number.isFinite(v) ? v : null)
      box.setCustomValidity('')
      absolute.hidden = true
      get('#restoreProfile').disabled = false
      const valid =
        Number.isFinite(v) &&
        (key === 'betap' ? v >= 0 && v <= model.betaMax : key === 'fp_ratio' ? v >= 0 && v <= 1 : v > 0)
      if (!valid) {
        explain(key)
        box.setCustomValidity(help.textContent)
        state.className = 'profile-state warn'
        state.textContent = '输入超出范围 · 保留上一条曲线'
        return
      }
      const name = key === 'betap' ? 'fp_ratio' : key
      a[name] = key === 'betap' ? model.weightForBeta(v) : v
      sync(name, a[name], input === box && key !== 'betap')
      refresh(key, input === box)
    }
  }
  get('#restoreProfile').onclick = () => {
    for (const [key, { box }] of Object.entries(rows)) {
      box.setCustomValidity('')
      if (key !== 'betap') sync(key, previous[key])
    }
    Object.assign(a, previous)
    dirty = true
    onEdit()
    refresh()
  }
  refresh()
  // 改了几何或主工况时不再沿用之前的磁面。
  return () => {
    if (!host.isConnected || !base) return
    base = null
    dirty = true
    refresh()
  }
}
