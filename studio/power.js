// 电源仿真。例：在 Ip 波形设计完成后点击“电源仿真”，选 PF9，点击曲线再回算磁面。
// 参数、计算结果和当前显示通道相互独立。所有请求用 SI 单位，仅显示时换算为 ms 和 kA。
import { fmt, esc, blue, green, purple, crossSection, bindLayers } from './plot.js'
import { mountPlots } from './panels.js'
import { runDesign } from './designer.js'
import { loopControls, loopSummary, feedbackPlots } from './power-loop.js'

const modelName = { average: '耦合 RL 快速估算', native: 'Simulink C 模型' }
const limitName = { table: '装置表', bridge: '理想整流桥', custom: '自定义' }
const red = '#c94728'
const ms = (t) => fmt(t * 1000, 3)
const ka = (i) => fmt(i / 1000, 3)

export function powerControls(q, ip, machine, info, control, group) {
  const native = q.model === 'native'
  const models = Object.entries(modelName).filter(([key]) => key === 'average' || info.native || native)
  const select = (key, label, list) => control(q, key, label, 1, list)
  const table = Object.fromEntries(machine.coils.map((c) => [c.name, c.max_V]))
  const start = ip.timeline.start_s
  const source = `<div class="ps-source"><b>CS · PF1–PF10</b><a href="#ip">编辑 Ip 波形 ↗</a></div>
    <p>预充磁从 ${ms(start)} ms 开始，目标 Ip 为 ${ka(ip.target_A)} kA。使用设计的最终总电流。</p>`
  const settings =
    select('model', '仿真方法', models) +
    (native
      ? `<p>用 40 μs 步长回放电源和电流内环，完整放电需要数分钟。可切换其他面板。</p>`
      : control(q, 'tau_s', '误差衰减 · ms', 1000) +
        `<p>用互感、电阻和电流变化率估算电压。衰减时间越短，反馈纠偏越快。</p>`)
  let voltage = select('voltage', native ? '对照电压' : '限压依据', Object.entries(limitName))
  if (q.voltage === 'custom') {
    q.limits_V ??= {}
    voltage +=
      '<p>输入各路对称电压的正幅值，单位 V。</p><div class="ps-limits">' +
      info.coilNames
        .map((name) => {
          q.limits_V[name] ??= table[name]
          return control(q.limits_V, name, name)
        })
        .join('') +
      '</div>'
  } else {
    voltage +=
      q.voltage === 'table'
        ? `<p>CS ±${fmt(table.CS)} V，PF1 ±${fmt(table.PF1)} V。按模型电阻，CS 在 30 kA 恒流时需要 ${fmt(info.R_ohm[0] * 30000, 1)} V。装置表的电压口径待核对。</p>`
        : `<p>按变压器二次侧电压估算理想桥幅值，忽略换相压降和换桥死区。</p>`
  }
  voltage += native
    ? '<p>此设置只用于核对电压需求，不改变 C 模型内部控制参数。</p>'
    : '<p>仿真按所选幅值对称限压。电流越限单独标记，不截断模型电流。</p>'
  return (
    group('前馈波形', source) +
    loopControls(q, info, control, group) +
    group('电源模型', settings) +
    group('电压设置', voltage) +
    '<p class="ps-offline">仅用于离线比较。仿真未接入装置控制系统。</p>'
  )
}

// 传给电源求解器的波形保留所有折点。回算磁面还需要各阶段剖面和涡流历史。
export function powerWaveform(d, frame = false) {
  const {
    time_s,
    Ip_A,
    coilNames,
    coilTraces_A,
    stages,
    geometry,
    grid,
    bounds,
    componentIp_A,
    componentKeys,
  } = d
  const data = { time_s, Ip_A, coilNames, coilTraces_A, trim: Boolean(d.trim) }
  if (frame) Object.assign(data, { stages, geometry, grid, bounds, componentIp_A, componentKeys })
  if (d.wall) data.wall = frame ? { drive: d.wall.drive, currents_A: d.wall.currents_A } : true
  if (frame === 'loop') {
    data.rampDown = d.rampDown
    if (d.cs) data.cs = { point_m: d.cs.point_m }
    if (d.wall) data.wall = { drive: d.wall.drive, plasmaFlux_Wb: d.wall.plasmaFlux_Wb }
  }
  return data
}

function saveCSV(r) {
  const keys = { reference_A: 'Iref_A', current_A: 'Isim_A' }
  if (r.feed_A) Object.assign(keys, { feed_A: 'Ifeed_A', correction_A: 'Icorrection_A' })
  const axes = new Map((r.axisFrames || []).map((f) => [f.index, f]))
  if (r.applied_V) keys.applied_V = r.model === 'native' ? 'U_sample_V' : 'U_interval_mean_V'
  if (r.mode) keys.mode = 'op_mode'
  // U_left、U_right 分别为该时刻前一段末端和后一段起点的需求，避免抹平斜率突变。
  const header = [
    'time_s',
    'Ip_A',
    ...(r.metrics ? ['Ip_sim_A', 'R_target_m', 'R_sim_m', 'Z_sim_m', 'GS_converged', 'net_wall_A'] : []),
    ...r.coilNames.flatMap((c) =>
      [...Object.values(keys), 'error_A', 'U_left_V', 'U_right_V', 'limit_V'].map((k) => c + '_' + k),
    ),
  ]
  const lines = r.time_s.map((t, i) =>
    [
      t,
      r.Ip_A[i],
      ...(r.metrics
        ? [
            r.simulatedIp_A[i],
            axes.get(i)?.targetR_m,
            axes.get(i)?.R_m,
            axes.get(i)?.Z_m,
            axes.get(i)?.valid,
            r.simulatedWall_A?.[i]?.reduce((a, b) => a + b, 0),
          ]
        : []),
      ...r.coilNames.flatMap((c, j) => [
        ...Object.keys(keys).map((k) =>
          i === 0 && k === 'applied_V' && r.model === 'average' ? '' : r[k][i][j],
        ),
        r.current_A[i][j] - r.reference_A[i][j],
        r.demandEnd_V[i - 1]?.[j] ?? '',
        r.demandStart_V[i]?.[j] ?? '',
        r.limits_V[j],
      ]),
    ].join(','),
  )
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([[header.join(','), ...lines].join('\r\n')], { type: 'text/csv' }))
  a.download = 'EXL50U-' + r.model + '-' + r.voltage + (r.loop ? '-' + r.loop : '') + '.csv'
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}

function overview(r) {
  const v = r.rows.filter((a) => a.demandOver_s > 0).length
  const over = r.rows.filter((a) => a.referenceOver || a.currentOver).map((a) => a.name)
  const duration = r.model === 'native' ? '超压需求' : '限压'
  return `<div class="ps-heading"><h2>全通道校核</h2><small>整段波形</small></div>
    <div class="ps-verdict"><span>需求超限 <b class="${v ? 'ps-warn' : ''}">${v} / ${r.rows.length}</b></span>
    <span>电流越限 <b class="${over.length ? 'ps-warn' : ''}">${over.join('、') || '无'}</b></span></div>
    <table class="ps-table"><thead><tr><th>线圈</th><th title="负载需求绝对值最大的带符号电压">需求峰值 V</th>
    <th title="指令与仿真采样的最大绝对误差">|ΔI| kA</th><th title="${r.model === 'native' ? '负载需求超过对照电压的累计时间' : '平均模型输出指令触及电压限幅的累计时间'}">${duration} ms</th></tr></thead>
    <tbody>${r.rows
      .map(
        (a, j) => `<tr data-channel="${j}"><td><button type="button">${esc(a.name)}</button></td>
    <td class="${a.demandOver_s > 0 ? 'ps-warn' : ''}">${fmt(a.peakDemand_V, 1)}</td>
    <td class="${a.currentOver || a.referenceOver ? 'ps-warn' : ''}">${ka(a.peakError_A)}</td>
    <td>${fmt((a.clip_s ?? a.demandOver_s) * 1000, 2)}</td></tr>`,
      )
      .join('')}</tbody></table>
    <div id="psDetail"></div>`
}

function channelPlots(r, j, host, time, pick) {
  const x = r.time_s.map((t) => t * 1000)
  const design = r.reference_A.map((a) => a[j] / 1000)
  const actual = r.current_A.map((a) => a[j] / 1000)
  const error = actual.map((v, i) => v - design[i])
  const native = r.model === 'native'
  // 同一个折点可有两个电压值，用重复的横坐标把左右极限画成垂直线。
  const voltageTime = x.slice(1).flatMap((v, i) => [x[i], v])
  const voltage = [['需求', blue, r.demandStart_V.flatMap((row, i) => [row[j], r.demandEnd_V[i][j]])]]
  if (r.applied_V)
    voltage.push([
      native ? '端电压采样' : '输出均值',
      red,
      r.applied_V.slice(1).flatMap((row, i) => [native ? r.applied_V[i][j] : row[j], row[j]]),
    ])
  const cap = r.limits_V[j]
  voltage.push(
    ['+' + fmt(cap, 1) + ' V', green, voltageTime.map(() => cap)],
    ['−' + fmt(cap, 1) + ' V', purple, voltageTime.map(() => -cap)],
  )
  return mountPlots(
    host,
    [
      {
        title: '电流跟踪',
        quantity: 'I',
        unit: 'kA',
        x,
        series: [
          ...(r.feed_A ? [['前馈', purple, r.feed_A.map((a) => a[j] / 1000)]] : []),
          [r.feed_A ? '电源指令' : '设计指令', blue, design],
          ['仿真电流', red, actual],
        ],
        dashes: ['6 3', 'none'],
      },
      {
        title: '负载电压',
        quantity: 'U',
        unit: 'V',
        x: voltageTime,
        series: voltage,
        dashes: ['none', 'none', '5 3', '5 3'],
      },
      { title: '跟踪误差', quantity: 'ΔI', unit: 'kA', x, series: [['仿真 − 指令', green, error]] },
    ],
    time * 1000,
    pick,
  )
}

function frameView(host, ip, f) {
  const a = f.planned,
    b = f.simulated
  const valid = a.converged && b.converged
  const y = b.converged ? b : a
  const kind = {
    'single-null': '单零点',
    'double-null': '双零点',
    limiter: '限制器',
    off: '无等离子体',
    startup: '低电流',
    unresolved: '未收敛',
  }
  const label = (v) => esc(kind[v.type] || v.type)
  const chart = y.converged
    ? crossSection(
        ip.machine,
        ip.case,
        'free',
        { baselineLabel: '设计 LCFS', lcfsLabel: b.converged ? '仿真 LCFS' : '设计 LCFS' },
        { ...y, bounds: f.bounds },
        valid ? a : null,
      )
    : ''
  host.innerHTML = `<div class="ps-heading"><h2>磁面回算 · ${ms(f.time_s)} ms</h2><small>Ip ${ka(f.Ip_A)} kA</small></div>
    <div class="ps-verdict"><span>设计 <b>${label(a)}</b></span><span>仿真 <b>${label(b)}</b></span></div>
    ${valid ? `<div class="ps-shift"><span>磁轴位移 <b>${fmt(f.axisDistance_m * 1000, 3)} mm</b></span><span>LCFS RMS <b>${fmt(f.lcfsRms_m * 1000, 3)} mm</b></span></div>` : ''}
    ${f.simulatedIp_A != null ? `<p>仿真 Ip ${ka(f.simulatedIp_A)} kA</p>` : ''}
    <p>${esc(f.note)}</p>
    ${f.wallDelta_A == null ? '' : `<p>净涡流变化 ${ka(f.wallDelta_A)} kA</p>`}
    ${chart && !valid ? `<p class="ps-warn">仅显示${b.converged ? '仿真' : '设计'}电流回算的磁面。</p>` : ''}
    ${chart}`
  if (chart) bindLayers(host, 'power')
}

// 选中时刻和线圈只重绘图表。回算使用从起点到该时刻的完整电流历史，不能只取最后一行。
export function powerView(center, right, r, ip, design, info) {
  const native = r.model === 'native'
  const start = ip.params.rise_s,
    end = start + ip.params.flat_s
  let j = 0,
    index = 0,
    updates = [],
    ticket = 0
  center.innerHTML = `<div class="top ps-title"><div><h2><span id="psCoil"></span> 电源响应 <span id="psSample"></span></h2>
    <small>${modelName[r.model]} · ${limitName[r.voltage]}${native ? '对照' : '限压'} · ${r.hasWall ? (r.hasTrim ? '含涡流补偿' : '含涡流计算') : '无涡流设计'}</small></div><button id="psCsv">导出 CSV</button></div>
    <div class="ps-time"><label>时刻 <input id="psTime" type="number" step="any" min="${ms(r.time_s[0])}" max="${ms(r.time_s.at(-1))}"> ms</label>
    <span id="psIp"></span><span class="ps-times"><button id="psStart">平顶开始</button><button id="psEnd">平顶结束</button></span><button id="psSolve" type="button">回算该时刻磁面 →</button></div>
    ${r.metrics ? '<div class="ps-tabs"><button id="psLoopTab">放电反馈</button><button id="psSupplyTab">电源跟踪</button></div>' : ''}
    <section id="psPlots"></section>`
  right.innerHTML = `<section id="psSummary">${loopSummary(r)}${overview(r)}</section><section id="psReturn" hidden><button class="link" id="psBack">← 全通道校核</button><section id="psFrame"></section></section>`
  let displayLoop = Boolean(r.metrics)
  const el = (id) => document.getElementById(id)
  const summary = el('psSummary'),
    result = el('psReturn'),
    solve = el('psSolve'),
    frame = el('psFrame')
  function back() {
    ticket++
    solve.disabled = false
    result.hidden = true
    summary.hidden = false
    right.scrollTop = 0
  }
  function pick(t) {
    if (!result.hidden) back()
    index = r.time_s.reduce((k, v, i) => (Math.abs(v - t) < Math.abs(r.time_s[k] - t) ? i : k), 0)
    const at = r.time_s[index]
    el('psTime').value = ms(at)
    el('psIp').textContent = 'Ip ' + ka((r.simulatedIp_A || r.Ip_A)[index]) + ' kA'
    readout()
    for (const update of updates) update(null, at * 1000)
  }
  function readout() {
    const output = r.current_A[index][j]
    const delta = output - r.reference_A[index][j]
    el('psSample').textContent =
      `仿真 ${ka(output)} kA　ΔI ${fmt(delta, 1)} A` + (native ? `　模式 ${r.mode[index][j]}` : '')
  }
  function channel(i) {
    j = i
    const a = r.rows[j]
    el('psCoil').textContent = a.name
    readout()
    for (const tr of summary.querySelectorAll('[data-channel]')) {
      const chosen = Number(tr.dataset.channel) === j
      tr.classList.toggle('ps-active', chosen)
      tr.querySelector('button').setAttribute('aria-pressed', chosen)
    }
    const times = [
      ['需求峰值', a.peakTime_s],
      ['最大误差', a.errorTime_s],
      ['首次超压', a.firstOver_s],
    ]
    const over = [a.referenceOver ? '指令越限' : '', a.currentOver ? '仿真电流越限' : ''].filter(Boolean)
    el('psDetail').innerHTML =
      `<h3>${esc(a.name)} · ${native ? '需求估算电阻 ' : ''}${fmt(info.R_ohm[j] * 1000, 2)} mΩ</h3>
      <p>电流范围 ${ka(a.lower_A)} 至 ${ka(a.upper_A)} kA　电压${native ? '对照' : '上限'} ±${fmt(r.limits_V[j], 1)} V</p>
      <p>仿真电流 ${ka(a.min_A)} 至 ${ka(a.max_A)} kA　|U| 峰值 ${fmt(r.appliedPeak_V[j], 1)} V</p>
      <p>误差 RMS ${ka(a.rmsError_A)} kA　需求超限 ${fmt(a.demandOver_s * 1000, 2)} ms</p>
      ${over.length ? `<p class="ps-warn">${over.join('、')}</p>` : ''}
      <div class="ps-jump">${times
        .filter((v) => v[1] != null)
        .map(([label, t]) => `<button data-at="${t}">${label}<b>${ms(t)} ms</b></button>`)
        .join('')}</div>
      <p>${esc(r.note)}</p>${native ? '<p>超压需求按 RL 估算，不代表 C 模型触发限幅。</p>' : ''}`
    if (r.metrics) {
      el('psLoopTab').setAttribute('aria-pressed', displayLoop)
      el('psSupplyTab').setAttribute('aria-pressed', !displayLoop)
    }
    updates = (displayLoop ? feedbackPlots : channelPlots)(r, j, el('psPlots'), r.time_s[index], pick)
  }
  if (r.metrics) {
    el('psLoopTab').onclick = () => {
      displayLoop = true
      channel(j)
    }
    el('psSupplyTab').onclick = () => {
      displayLoop = false
      channel(j)
    }
  }
  summary.onclick = (e) => {
    const row = e.target.closest('[data-channel]')
    const jump = e.target.closest('[data-at]')
    if (row) channel(Number(row.dataset.channel))
    if (jump) pick(Number(jump.dataset.at))
  }
  // 图表回调已经返回秒，手动输入的时刻仍是毫秒。
  el('psTime').onchange = (e) => pick(e.target.value === '' ? r.time_s[index] : Number(e.target.value) / 1000)
  el('psTime').onkeydown = (e) => {
    if (e.key === 'Enter') e.target.blur()
  }
  el('psStart').onclick = () => pick(start)
  el('psEnd').onclick = () => pick(end)
  el('psCsv').onclick = () => saveCSV(r)
  el('psBack').onclick = back
  solve.onclick = async () => {
    const id = ++ticket
    summary.hidden = true
    result.hidden = false
    right.scrollTop = 0
    solve.disabled = true
    frame.innerHTML = '<p role="status">正在重算涡流和两组自由边界…</p>'
    try {
      const data = await runDesign({
        task: 'power_frame',
        params: {},
        ip_request: ip,
        waveform: powerWaveform(design, true),
        current_A: r.current_A,
        simulatedIp_A: r.simulatedIp_A,
        simulatedWall_A: r.simulatedWall_A,
        check_time_s: r.time_s[index],
      })
      if (data.error) throw Error(data.error)
      if (id !== ticket || !frame.isConnected) return
      r.frame = data.result
      frameView(frame, ip, r.frame)
    } catch (error) {
      if (id === ticket) frame.innerHTML = '<p class="error">' + esc(error.message) + '</p>'
    } finally {
      if (id === ticket) solve.disabled = false
    }
  }
  pick(start)
  channel(0)
}
