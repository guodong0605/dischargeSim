import { bindKeyframes, toolbar } from './keyframes.js'
// Ip 面板。时间和电流统一用 s、A 传输，只有读数和坐标轴换成 ms、kA。
// 例：先运行节点设计，再选择“计算平衡演化”。预览、回放和 CSV 均引用同一时间轴。
import { esc, fmt, crossSection, bindLayers, blue, orange, green, purple } from './plot.js'
import { mountPlots, coilPlot } from './panels.js'

const kind = {
  limiter: '限制器',
  'double-null': '双零偏滤器',
  'single-null': '单零偏滤器',
  unresolved: '未收敛',
  off: '电流归零',
  reset: '线圈复位',
  null: '零场',
  startup: '启动阶段',
  sample: '波形采样',
}
const ka = (value) => fmt(value / 1000, 3)
const ms = (t) => fmt(t * 1000, 4) + ' ms'

export function initTimeline(q, base) {
  const fresh = q.staged === undefined
  if (fresh) {
    q.staged = true
    q.target_A = 500000
    q.rise_s = 0.4
    q.timeline.start_s = -0.5
    q.timeline.ec_reference = 'resonance'
    q.timeline.traceCoil = 'CS'
  }
  q.timeline = { ...base.timeline, ...q.timeline }
  const a = q.timeline
  // 旧请求沿用节点系数。新建波形按伏秒反算 CS，预览也计算涡流波形。
  q.cs_mode ??= fresh ? 'flux' : 'nodes'
  q.cs_reset_s ??= 0.4
  q.wall_preview ??= fresh
  a.premag ??= fresh ? 'ramp' : 'hold'
  a.transition ??= fresh ? 'shaped' : 'linear'
  a.ramp_down ??= fresh ? 'reverse' : 'legacy'
  q.wall_drive ??= 'combined'
  q.frame_dt_s ??= 0.05
  q.min_ip_A ??= 20000
  q.warm_start ??= true
  q.eddy_trim ??= fresh
  q.trim_limit_A ??= 2000
}

// SE global_fit.m 的 XL 时间节点。保留用户已传入的平衡、剖面和零场设计。
export function applyXL(q) {
  Object.assign(q, {
    target_A: 500000,
    rise_s: 0.3,
    flat_s: 0.5,
    fall_s: 0.295,
    frame_dt_s: 0.05,
    wall_drive: 'combined',
    eddy_trim: true,
    warm_start: true,
    trim_limit_A: 2000,
    min_ip_A: 20000,
    cs_mode: 'nodes',
    wall_preview: false,
  })
  Object.assign(q.timeline, {
    start_s: -0.5,
    premag: 'ramp',
    startup: 'ecrh',
    seed_A: 40000,
    seed_radius_m: 0.2,
    ec_reference: 'fit',
    hold_s: 0.015,
    transition: 'shaped',
    ramp_down: 'legacy',
    limiter_s: 0.12,
    limiter_fraction: 0.5,
  })
}

export function stageControls(q, control, group, note) {
  const a = q.timeline
  const row = (k, label, scale = 1, list = null) => control(a, k, label, scale, list)
  const startup = a.keyframes?.find((n) => n.id === 'start')
  const ref = (key) =>
    a[key + '_case']
      ? note('已载入 ' + ka(a[key + '_case'].plasma.Ip_A) + ' kA 参考平衡。') +
        `<button type="button" data-clear="${key}">恢复 SE 工况</button>`
      : note('参考电流取自工况，按阶段 Ip 缩放。')
  return (
    group(
      'EC 辅助启动',
      row('startup', '启动方式', 1, [
        ['ecrh', 'EC 辅助'],
        ['ohmic', '零场击穿'],
      ]) +
        row('seed_A', '0 ms 的 Ip · kA', 0.001) +
        row('ec_reference', '启动平衡', 1, [
          ['resonance', '最内有效共振层'],
          ['fit', '小电流等磁通拟合'],
          ['archive', '旧 SE 模板'],
        ]) +
        row('ec_frequency_GHz', 'EC 频率', 1, [
          [28, '28 GHz EC'],
          [50, '50 GHz EC'],
        ]) +
        row('ec_BtR_Tm', '|RBφ| · T·m') +
        row('seed_radius_m', '拟合小半径 · m') +
        row('hold_s', '0 ms 后保持 · ms', 1000) +
        note(
          startup && ['fixed', 'null'].includes(startup.source)
            ? '0 ms 已保存独立设计。要改启动参数，请先在该时刻的设置中恢复原始阶段参考。'
            : 'EC 从 −200 ms 开始建流。按启动高度筛选基频和二次谐波，取有效区域内半径最小的共振层作为 0 ms 电流重心目标。',
        ),
    ) +
    group(
      'CS 伏秒设计',
      control(q, 'cs_mode', 'CS 电流', 1, [
        ['flux', '按伏秒反算'],
        ['nodes', '沿用节点系数'],
      ]) +
        control(q, 'cs_reset_s', 'Ip 归零后复位 · ms', 1000) +
        note(
          '按伏秒反算时，CS 与配套 PF 按零场比例一起调整。平顶仍有电阻消耗。复位填 0 表示与 Ip 同步归零，请核对伏秒偏差。',
        ) +
        '<a class="ip-guide" href="/verification/cs_reference/23837.pdf" target="_blank" rel="noopener">查看 #23837 实测波形（PDF）↗</a>',
    ) +
    group(
      '平衡演化',
      row('transition', '位形过渡', 1, [
        ['shaped', 'SE + 启动过渡拟合'],
        ['se', 'SE · 单位 Ip 混合'],
        ['linear', '节点电流线性插值'],
      ]) +
        row('ramp_down', '降流路径', 1, [
          ['reverse', '按 Ip 反向过渡'],
          ['legacy', '沿用原时序'],
        ]) +
        control(q, 'wall_drive', '涡流驱动', 1, [
          ['combined', '线圈 + 等离子体'],
          ['coil', '仅线圈'],
          ['off', '忽略涡流'],
        ]) +
        control(q, 'wall_preview', '预览时计算涡流波形') +
        control(q, 'frame_dt_s', '平衡帧距 · ms', 1000) +
        control(q, 'min_ip_A', '起算 |Ip| · kA', 0.001) +
        control(q, 'warm_start', '沿用上一帧初值') +
        control(q, 'eddy_trim', '对称 PF 补偿涡流场') +
        control(q, 'trim_limit_A', '每路增量上限 · kA', 0.001) +
        '<button type="button" class="ip-primary" id="solveEvolution">计算平衡演化</button>' +
        note(
          '预览显示无涡流参考磁面。计算平衡演化时，按所选驱动每 1 ms 推进涡流，将涡流场叠加到各帧再求平衡。',
        ),
    ) +
    group(
      '预充磁与 SE 示例',
      '<button type="button" id="xlPreset">载入 SE · XL 时序与补偿示例</button>' +
        '<button type="button" id="xptPreset">载入 550 ms 次级 X 点示例</button>' +
        row('start_s', '预充起点 · ms', 1000) +
        row('premag', '预充方式', 1, [
          ['ramp', '分段升至零场'],
          ['hold', '已预充并保持'],
        ]) +
        note(
          a.keyframes?.some((v) => v.id === 'pre' && v.source === 'null')
            ? '预充磁使用该时刻保存的零场基准。'
            : 'CS 取零场面板的设定。示例采用 XL 时序、涡流和对称 PF 补偿。',
        ),
    ) +
    group(
      '限制器节点',
      row('limiter_s', '时刻 · ms', 1000) +
        row('limiter_fraction', '平台 Ip 占比') +
        row('limiter_null', '零场系数') +
        row('limiter_scale', '平衡系数') +
        ref('limiter'),
    ) +
    group(
      '偏滤器与平顶',
      row('flat_null', '零场系数') +
        row('divertor_scale', '平衡系数') +
        ref('divertor') +
        note('可由固定或自由边界写入平衡分量。按伏秒反算时，零场系数由磁通需求决定。'),
    )
  )
}

export function transferButtons() {
  return `<div class="transfer">
    <div><button type="button" data-stage="limiter">写入 Ip · 限制器</button><small>升流限制器阶段，SE 降流时回切使用</small></div>
    <div><button type="button" data-stage="divertor">写入 Ip · 偏滤器</button><small>形成偏滤器及维持平顶时使用</small></div>
  </div>
  <p>写入本次线圈电流和等离子体参数，替换对应参考，平衡系数重置为 1。按阶段 Ip 缩放，不改时刻和独立设计的节点。</p>`
}

function phase(t, stages) {
  if (t > stages.at(-1).time_s) return 'CS 复位'
  if (t < 0) return t >= -0.2 && stages.some((s) => s.time_s === 0 && s.Ip_A) ? 'EC 建流' : '预充磁'
  const j = stages.findIndex((s) => s.time_s > t)
  if (j < 1) return '放电结束'
  return stages[j - 1].label + ' → ' + stages[j].label
}

// 仅绘制当前帧真实返回的几何。失败或低电流时仍显示当时的线圈电流，避免残留上一帧 LCFS。
export function showPulseFrame(center, d, c, bounds, frame, title = '平衡演化', reference = null) {
  const name = (frame.source === 'fixed' ? '回算 · ' : '') + (kind[frame.type] || frame.type)
  const status = frame.converged ? `${frame.warm ? '热启动' : '独立求解'} · ${frame.steps} 轮` : frame.reason
  const validation = []
  if (frame.difference) validation.push(`LCFS 偏差 RMS ${fmt(frame.difference.rms_m * 1000, 2)} mm`)
  for (const p of frame.secondaryChecks || []) {
    const label = p.outsideGrid
      ? '超出网格'
      : `|Bp| ${fmt(p.Bp_T * 10000, 2)} G · ${p.saddle_m ? '附近鞍点偏移 ' + fmt(p.distance_m * 1000, 2) + ' mm' : '附近未找到独立鞍点'}`
    validation.push('次级 X 点目标  ' + label)
  }
  const result = { ...frame, bounds }
  if (frame.centroid_m) result.profiles = { currentCentroid_m: frame.centroid_m }
  center.innerHTML =
    `<div class="top"><h2>${esc(title)} · ${ms(frame.time_s)}</h2><small class="${frame.type === 'unresolved' ? 'warn' : ''}">${esc(name)}</small></div>
    <div class="pulse-state"><span>Ip ${ka(frame.Ip_A)} kA</span>${frame.wall_A != null ? `<span>净涡流 ${ka(frame.wall_A)} kA</span>` : ''}${status ? `<span>${esc(status)}</span>` : ''}</div>${validation.length ? `<div class="pulse-state kf-check">${validation.map((v) => `<span>${esc(v)}</span>`).join('')}</div>` : ''}` +
    crossSection(d, c, frame.type === 'null' ? 'null' : 'free', { component: 'Bz' }, result, reference)
  bindLayers(center, 'ip')
}

function exportCsv(r) {
  const header = ['time_ms', 'Ip_A', ...r.coilNames.map((n) => n + '_A')]
  if (r.wall) header.push('net_eddy_A')
  if (r.cs) header.push('Vloop_V', 'demand_Wb', 'CS_Wb', 'PF_Wb', 'eddy_Wb', 'supply_Wb', 'error_Wb')
  const rows = r.time_s.map((t, i) => {
    const data = [fmt(t * 1000, 9), r.Ip_A[i], ...r.coilTraces_A[i]]
    if (r.wall) data.push(r.wall.net_A[i])
    if (r.cs) {
      if (t < 0 || i > r.cs.endIndex) data.push(...Array(7).fill(''))
      else
        data.push(
          r.Vloop_V[i],
          r.voltSeconds[i],
          r.cs.cs_Wb[i],
          r.cs.pf_Wb[i],
          r.cs.wall_Wb[i],
          r.cs.supply_Wb[i],
          r.cs.error_Wb[i],
        )
    }
    return data.join(',')
  })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(new Blob([[header.join(','), ...rows].join('\r\n')], { type: 'text/csv' }))
  link.download = 'EXL50U-Ip-coils.csv'
  link.click()
  setTimeout(() => URL.revokeObjectURL(link.href), 1000)
}

export function stageView(d, c, q, r, center, right, actions) {
  const a = q.timeline,
    names = r.coilNames,
    stages = r.stages,
    evo = r.evolution,
    wall = r.wall
  const times = r.time_s.map((t) => t * 1000)
  const keys = stages.map((s) => s.index)
  const lookup = evo?.frames || stages
  const byIndex = new Map(lookup.map((f) => [f.index, f]))
  const closest = (list, time) =>
    list.reduce((best, f) => (Math.abs(time - f.time_s) < Math.abs(time - best.time_s) ? f : best))
  const good = lookup.filter((f) => f.converged)
  const selected = stages.find((s) => s.id === actions.active)
  const main =
    stages.find((s) => s.source === 'fixed') ||
    stages.find((s) => s.id === 'divertor') ||
    closest(stages, q.rise_s)
  let index = selected?.index ?? (evo && good.length ? closest(good, main.time_s).index : main.index)
  let timer = null
  const drive = wall
    ? (wall.drive === 'combined' ? '联合驱动' : '仅线圈') + (r.trim ? ' + PF 补偿' : '')
    : '无涡流'
  const summary = evo
    ? `${drive} · ${evo.solved}/${evo.solved + evo.failed} 帧收敛 · ${evo.warm} 帧热启动 · ${fmt(evo.seconds, 2)} s`
    : wall
      ? `波形含涡流 · ${drive}，磁面为无涡流参考`
      : '节点预览 · 未叠加涡流'
  right.innerHTML = `<section class="stage-nav" aria-label="关键时刻">${stages.map((s, i) => `<button data-node="${i}" data-source="${esc(s.source)}" title="${esc(s.label)} · ${ms(s.time_s)} · ${ka(s.Ip_A)} kA"><span>${esc(s.label)}</span><small>${ms(s.time_s)}</small></button>`).join('')}</section>
    ${toolbar}
    <section id="ipChart"></section><section id="allCoils"></section>
    <section class="pulse-tools"><span>${summary}</span><button id="coilCsv">导出波形 CSV</button><button id="checkPower">电源仿真 →</button></section>
    ${r.cs ? `<div class="pulse-note" id="csSummary">CS 伏秒反算${r.cs.limited ? ' · <strong class="warn">触及限流</strong>' : ''}　最大伏秒偏差 ${fmt(r.cs.peakError_Wb, 5)} V·s<br>Ip 归零于 ${ms(r.time_s[r.cs.endIndex])}，CS 复位于 ${ms(r.time_s.at(-1))}。</div>` : ''}
    ${r.ecSeed?.R_res_m ? `<div class="pulse-note" id="ecSummary">${r.ecSeed.frequency_GHz} GHz EC · n = ${r.ecSeed.harmonic}　共振层 R = ${fmt(r.ecSeed.R_res_m, 5)} m<br>0 ms 设计重心 ${fmt(r.ecSeed.centroid_m[0], 5)} m，无涡流回算 ${r.ecSeed.freeCentroid_m ? fmt(r.ecSeed.freeCentroid_m[0], 5) + ' m' : '未收敛'}。</div>` : ''}
    ${r.transitionNote ? `<div class="pulse-note">${esc(r.transitionNote)}</div>` : ''}
    ${r.trim?.limited ? `<div class="pulse-note">${esc(r.trim.limitedPairs?.map((p) => p.join('/')).join('、') || 'PF')} ${r.trim.polarityLimited ? ' 补偿受供电极性约束' : ' 补偿已限幅'} · 最大增量 ${ka(r.trim.peak_A)} kA</div>` : ''}
    ${
      evo?.failed
        ? `<div class="pulse-note">未收敛 · ${lookup
            .filter((f) => f.type === 'unresolved')
            .slice(0, 10)
            .map((f) => ms(f.time_s))
            .join('、')}${evo.failed > 10 ? ' …' : ''}</div>`
        : ''
    }
    ${r.exceeded.length ? `<p class="error">超出额定电流　${esc(r.exceeded.join('、'))}</p>` : ''}
    ${evo ? `<section class="playback pulse-player"><button id="playPulse">播放</button><button id="prevPulse" aria-label="上一帧">‹</button><input type="range" min="0" max="${lookup.length - 1}" aria-label="平衡时刻"><button id="nextPulse" aria-label="下一帧">›</button><output></output></section>` : ''}
    <section id="evolutionPlots"></section>
    <section class="stage-coil">线圈电流分解<select aria-label="分解线圈">${names.map((n) => `<option ${a.traceCoil === n ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></section>
    <section id="partsChart"></section><section id="stageInfo"></section><section id="loopChart"></section>`
  const el = (s) => right.querySelector(s)
  const showActions = bindKeyframes(right, q, r, actions, stop)
  const select = el('.stage-coil select')
  const player = el('.pulse-player input')
  const charts = []
  const pick = (t) => {
    stop()
    // 预览允许读取每个毫秒点。演化模式吸附到实际计算帧。
    if (evo) open(closest(lookup, t).index)
    else {
      const offset = r.time_s.findIndex((x) => x >= t - 1e-10)
      open(offset < 0 ? times.length - 1 : offset)
    }
  }
  const mount = (id, plots) => mountPlots(el(id), plots, times[index], pick)
  const nodes = r.knotTimes_s.map((t) => t * 1000)
  const kilo = (arr) => arr.map((v) => v / 1000)
  const duringIp = (arr) => arr.map((v, i) => (times[i] < 0 || i > r.cs?.endIndex ? null : v))
  charts.push(
    ...mount('#ipChart', [
      {
        title: '等离子体电流 Ip',
        ec: a.startup === 'ecrh',
        quantity: 'Ip',
        x: times,
        unit: 'kA',
        nodes,
        series: [['目标 Ip', blue, kilo(r.Ip_A)]],
      },
    ]),
  )
  charts.push(...mount('#allCoils', [coilPlot(d, r, r.time_s, true)]))
  const extra = []
  if (r.cs)
    extra.push({
      title: '中心螺线管 CS · 含复位段',
      quantity: 'CS',
      x: times,
      unit: 'kA',
      series: [['CS', blue, kilo(r.coilTraces_A.map((row) => row[names.indexOf('CS')]))]],
    })
  if (wall)
    extra.push({
      title: '真空室净环向涡流',
      quantity: 'Ieddy',
      x: times,
      unit: 'kA',
      series: [['净涡流', orange, kilo(wall.net_A)]],
    })
  if (wall) {
    const gauss = (values) => values.map((v) => v * 1e4)
    const series = [['涡流场', orange, gauss(wall.eddyBz_T)]]
    if (r.trim) {
      series.unshift(['补偿前', purple, gauss(wall.originalEddyBz_T)])
      series.push(
        ['PF 增量', blue, gauss(wall.trimBz_T)],
        ['残余场', green, gauss(wall.eddyBz_T.map((v, i) => v + wall.trimBz_T[i]))],
      )
    }
    extra.push({
      title: `涡流对 Bz 的影响 · R = ${fmt(wall.point_m[0])} m，Z = ${fmt(wall.point_m[1])} m`,
      quantity: 'Bz',
      unit: 'G',
      x: times,
      series,
    })
  }
  if (evo) {
    const x = lookup.map((f) => f.time_s * 1000)
    const series = (key) => lookup.map((f) => f[key]?.[0] ?? null)
    extra.push(
      {
        title: '磁轴与电流重心',
        quantity: 'R',
        x,
        unit: 'm',
        series: [
          ['磁轴', blue, series('axis')],
          ['电流重心', orange, series('centroid_m')],
        ],
      },
      {
        title: 'LCFS 径向范围',
        quantity: 'R',
        x,
        unit: 'm',
        series: [
          [
            '内侧',
            green,
            lookup.map((f) =>
              f.converged && f.boundary ? Math.min(...f.boundary.map((pt) => pt[0])) : null,
            ),
          ],
          [
            '外侧',
            purple,
            lookup.map((f) =>
              f.converged && f.boundary ? Math.max(...f.boundary.map((pt) => pt[0])) : null,
            ),
          ],
        ],
      },
    )
  }
  charts.push(...mount('#evolutionPlots', extra))
  charts.push(
    ...mount('#loopChart', [
      {
        title: '等效环电压估算 · 0 ms 起',
        quantity: 'Vloop',
        x: times,
        unit: 'V',
        series: [['Vloop', purple, duringIp(r.Vloop_V)]],
      },
      {
        title: '累计伏秒 · 0 ms 起',
        quantity: '∫ Vloop dt',
        x: times,
        unit: 'V·s',
        series: [
          ['需求', green, duringIp(r.voltSeconds)],
          ...(r.cs
            ? [
                ['供给', blue, duringIp(r.cs.supply_Wb)],
                ['需求 − 供给', orange, duringIp(r.cs.error_Wb)],
              ]
            : []),
        ],
        dashes: ['', '5 3'],
      },
      ...(r.cs
        ? [
            {
              title: '伏秒分解 · 固定参考环',
              quantity: 'ΔΦ',
              x: times,
              unit: 'V·s',
              series: [
                ['电感', '#ad3c77', duringIp(r.cs.inductive_Wb)],
                ['电阻', '#776b18', duringIp(r.voltSeconds.map((v, i) => v - r.cs.inductive_Wb[i]))],
                ['CS', blue, duringIp(r.cs.cs_Wb)],
                ['PF', green, duringIp(r.cs.pf_Wb)],
                ...(wall ? [['涡流', orange, duringIp(r.cs.wall_Wb)]] : []),
              ],
            },
          ]
        : []),
    ]),
  )
  function parts() {
    const n = select.value,
      j = names.indexOf(n)
    const column = (data) => kilo(data.map((row) => row[j]))
    return mount('#partsChart', [
      {
        title: n + ' 电流',
        quantity: n,
        x: times,
        unit: 'kA',
        series: [
          ['零场分量', orange, column(r.zero_A)],
          ['平衡分量', green, column(r.equilibrium_A)],
          ...(r.trim_A ? [['涡流补偿', purple, column(r.trim_A)]] : []),
          ['总电流', blue, column(r.coilTraces_A)],
        ],
      },
    ])[0]
  }
  let updateParts = parts()

  function info(frame, title) {
    const n = select.value,
      j = names.indexOf(n),
      current = r.coilTraces_A[index],
      zero = r.zero_A[index],
      eq = r.equilibrium_A[index],
      delta = r.trim_A?.[index]
    const expanded = el('#stageInfo details')?.open
    el('#stageInfo').innerHTML = `<h3>${esc(title)} · ${ms(frame.time_s)}</h3>
    <p>Ip = ${ka(frame.Ip_A)} kA　CS = ${ka(current[names.indexOf('CS')])} kA</p>
    <p>${esc(n)} 总电流 ${ka(current[j])} kA = 零场 ${ka(zero[j])} + 平衡 ${ka(eq[j])}${delta ? ` + 补偿 ${ka(delta[j])}` : ''} kA</p>
    ${r.trim ? `<p>PF 成对补偿峰值 ${ka(r.trim.peak_A)} kA${r.trim.limited ? '，已限幅' : ''}。${esc(r.trim.note)}</p>` : ''}
    ${frame.type === 'null' ? `<p>目标区残余场 RMS　${fmt(frame.rms_T * 1e4)} G</p>` : ''}
    ${frame.plasma ? `<p class="${frame.converged ? 'good' : 'warn'}">${kind[frame.type]}　${esc(frame.reason)}　${frame.steps} 轮</p><p>参考 R₀ = ${fmt(frame.plasma.R0_m)} m　压力项权重 ${fmt(frame.plasma.profile.fp_ratio)}</p>` : ''}
    ${frame.difference ? `<p>回算与目标 LCFS 的双向距离　RMS ${fmt(frame.difference.rms_m * 1e3, 2)} mm，最大 ${fmt(frame.difference.max_m * 1e3, 2)} mm</p>` : ''}
    ${(frame.secondaryChecks || []).map((p) => `<p>次级目标 (${p.target_m.map((x) => fmt(x, 4)).join(', ')}) m　${p.outsideGrid ? '超出网格' : `|Bp| ${fmt(p.Bp_T * 1e4, 2)} G，Δψ ${fmt(p.delta_Wb_rad * 1e3, 3)} mWb/rad。${p.saddle_m ? `附近鞍点 (${p.saddle_m.map((v) => fmt(v, 4)).join(', ')}) m，Δψ ${fmt(p.saddleDelta_Wb_rad * 1e3, 3)} mWb/rad` : '未找到独立鞍点'}。局部检查半径 ${fmt(p.radius_m * 1e3, 1)} mm，尚未验证偏滤器腿连接。`}</p>`).join('')}
    ${frame.xpoints?.length ? `<p>X 点 (R, Z) / m　${frame.xpoints.map((p) => p.map((v) => fmt(v, 4)).join(', ')).join('　')}</p>` : ''}
    <details ${expanded ? 'open' : ''}><summary>各线圈分量 · kA</summary><table><tr><th>线圈</th><th>零场</th><th>平衡</th>${delta ? '<th>补偿</th>' : ''}<th>合计</th></tr>${names.map((n, i) => `<tr><td>${esc(n)}</td><td>${ka(zero[i])}</td><td>${ka(eq[i])}</td>${delta ? `<td>${ka(delta[i])}</td>` : ''}<td>${ka(current[i])}</td></tr>`).join('')}</table></details>
    <p>${evo ? '点曲线定位最近的平衡帧。低电流和未收敛帧留空。' : '点曲线读取毫秒波形。只有设计节点提供无涡流参考磁面。'} PF13、PF14 为被动结构，图中仅列给定电流。</p>
    ${wall ? `<p>${wall.modes} 模态 · ${wall.centers_m.length} 个涡流回路 · 预充起点涡流为零。${wall.drive === 'combined' ? '使用各位形的电流分布估算等离子体磁链，单次叠加涡流外场。' : '仅用线圈变化驱动。'}</p>` : ''}
    ${a.startup === 'ecrh' ? `<p>${esc(r.startupSource)}</p>` : ''}
    ${r.cs && frame.time_s >= 0 && index <= r.cs.endIndex ? `<p>参考环 R = ${fmt(r.cs.point_m[0], 3)} m，Z = ${fmt(r.cs.point_m[1], 3)} m。需求 ${fmt(r.voltSeconds[index], 5)} V·s，供给 ${fmt(r.cs.supply_Wb[index], 5)} V·s。</p>` : ''}
    <p>环压采用常数 Lp、Rp 估算，未校核各电源电压。波形用于离线设计。</p>`
  }
  function open(i) {
    index = i
    const stage = stages.find((s) => s.index === i)
    const title = stage?.label || phase(r.time_s[i], stages)
    const frame = byIndex.get(i) || {
      time_s: r.time_s[i],
      Ip_A: r.Ip_A[i],
      type: 'sample',
      reason: '尚未求解本时刻磁面',
      currents_A: Object.fromEntries(names.map((n, j) => [n, r.coilTraces_A[i][j]])),
    }
    const view = frame.time_s === 0 && r.ignition ? { ...frame, ...r.ignition, type: 'null' } : { ...frame }
    if (r.ecSeed?.R_res_m && view.time_s >= -0.2 && view.time_s <= 0) view.resonance = r.ecSeed
    if (r.cs && index >= r.cs.endIndex && index < times.length - 1) {
      view.type = 'reset'
      view.reason = 'Ip 已归零，CS 与配套 PF 正在复位'
      view.currents_A = Object.fromEntries(names.map((name, j) => [name, r.coilTraces_A[index][j]]))
    }
    if (stage?.targetBoundary && view.type !== 'null') {
      view.target = stage.targetBoundary
      view.controls = a.keyframes?.find((x) => x.id === stage.id)?.fixed_params?.controls
    }
    showActions(stage, r.time_s[i])
    const caption = !evo && wall && view.converged ? title + ' · 无涡流参考' : title
    showPulseFrame(center, d, c, r.bounds, view, caption, evo && wall && stage?.converged ? stage : null)
    for (const btn of right.querySelectorAll('[data-node]'))
      btn.setAttribute('aria-pressed', keys[btn.dataset.node] === i)
    const nav = el('.stage-nav'),
      active = nav.querySelector('[aria-pressed=true]')
    if (active) {
      const delta = active.getBoundingClientRect().left - nav.getBoundingClientRect().left
      if (delta < 8 || delta + active.offsetWidth > nav.clientWidth - 8)
        nav.scrollLeft += delta - (nav.clientWidth - active.offsetWidth) / 2
    }
    for (const update of [...charts, updateParts]) update(null, times[i])
    if (evo) {
      player.value = lookup.indexOf(frame)
      el('.pulse-player output').textContent = ms(frame.time_s)
    }
    info(view, title)
  }
  function stop() {
    if (timer !== null) clearInterval(timer)
    timer = null
    if (el('#playPulse')) el('#playPulse').textContent = '播放'
  }
  if (evo) {
    const play = el('#playPulse')
    function step(delta) {
      const next = Math.max(0, Math.min(lookup.length - 1, Number(player.value) + delta))
      open(lookup[next].index)
      if (next === lookup.length - 1) stop()
    }
    play.onclick = () => {
      if (timer !== null) return stop()
      if (Number(player.value) === lookup.length - 1) open(lookup[0].index)
      play.textContent = '暂停'
      timer = setInterval(() => {
        if (!play.isConnected || right.inert) return stop()
        step(1)
      }, 420)
    }
    player.oninput = () => {
      stop()
      open(lookup[Number(player.value)].index)
    }
    el('#prevPulse').onclick = () => {
      stop()
      step(-1)
    }
    el('#nextPulse').onclick = () => {
      stop()
      step(1)
    }
  }
  el('#coilCsv').onclick = () => exportCsv(r)
  el('#checkPower').onclick = () => { location.hash = 'power' }
  for (const btn of right.querySelectorAll('[data-node]'))
    btn.onclick = () => {
      stop()
      open(keys[btn.dataset.node])
    }
  select.onchange = () => {
    a.traceCoil = select.value
    updateParts = parts()
    open(index)
  }
  open(index)
}
