// 外环参数、误差读数和三幅反馈曲线。例：选“闭环修正”，勾选无外环对照，点击运行。
// 只展示求解器给出的有效磁轴。位置缺测时保留曲线断点，不能填 0 或沿用上次读数。
import { fmt, blue, green, purple } from './plot.js'
import { mountPlots } from './panels.js'
import { foldGroup } from './physics.js'

export const loopLabels = { fixed: '固定 Ip 回放', observe: '动态 Ip · 无外环', feedback: '闭环修正' }

export function loopControls(q, info, control, group) {
  q.loop ??= 'fixed'
  let mode = control(q, 'loop', '运行方式', 1, Object.entries(loopLabels))
  if (q.loop === 'fixed')
    return group('放电反馈', mode + '<p>沿用设计 Ip，检查电源跟踪。选择闭环修正可让磁轴和 Ip 参与控制。</p>')
  const f = (q.feedback ??= {})
  const cfg = info.rzip
  for (const key of ['start_s', 'stop_s', 'K', 'J', 'D', 'maxdu_rate']) f[key] ??= structuredClone(cfg[key])
  f.ip ??= true
  f.axis ??= true
  f.align ??= true
  f.offset_m ??= 0
  f.compare ??= false
  const offset = control(f, 'offset_m', '磁轴目标偏移 · mm', 1000)
  if (q.loop === 'observe')
    return group(
      '放电反馈',
      mode + offset + '<p>电源仅接收前馈。由电路推进 Ip，每 30 ms 求解一次磁轴位置。</p>',
    )
  const field = (key, name, scale = 1) => control(f, key, name, scale)
  mode +=
    field('ip', 'Ip 反馈') +
    field('axis', '磁轴 R 反馈') +
    offset +
    field('start_s', '反馈开始 · ms', 1000) +
    field('stop_s', '反馈结束 · ms', 1000) +
    field('align', '对齐目标与测量时刻') +
    '<p>每 30 ms 用上一帧测量修正后续电流。取消对齐时使用当前目标，复现原工程时序。</p>' +
    field('compare', '同时计算无外环对照')
  const gain = (j) =>
    ['K', 'J', 'D', 'maxdu_rate']
      .map((k, i) =>
        control(
          f[k],
          j,
          ['比例增益 K', '积分时间 · ms', '微分时间 · ms', '修正限速 · kA/s'][i],
          [1, 1000, 1000, 0.001][i],
        ),
      )
      .join('')
  const pid = `<h4>Ip 环 · CS、PF1–8</h4>${gain(0)}<h4>磁轴 R 环 · PF9、PF10</h4>${gain(1)}
    <p>积分时间设为 0 关闭积分。限速为 0 时保持上次修正量。位置环只使用已收敛的磁轴。</p>`
  return group('放电反馈', mode) + foldGroup('反馈增益与限速', pid, false)
}

export function loopSummary(r) {
  if (!r.metrics) return ''
  const row = (label, m) => `<tr><td>${label}</td><td>${fmt(m.ipRms_A / 1000, 3)}</td>
    <td>${m.axisRms_m == null ? '—' : fmt(m.axisRms_m * 1000, 2)}</td><td>${m.valid}/${m.total}</td></tr>`
  return `<section class="loop-summary"><h3>放电跟踪 · RMS 误差</h3>
     <table><thead><tr><th>外环</th><th>Ip (kA)</th><th>R (mm)</th><th>有效磁轴</th></tr></thead>
     <tbody>${r.baseline ? row('关闭', r.baseline.metrics) : ''}${row(r.loop === 'feedback' ? '开启' : '关闭', r.metrics)}</tbody></table>
     <p>${fmt(r.metrics.end_s * 1000)} ms 残余 Ip 为 ${fmt(r.metrics.ipEnd_A / 1000, 3)} kA。${r.metrics.valid < r.metrics.total ? '磁轴误差只统计有效帧，缺测帧不参与位置反馈。' : ''}</p>
     <p>0 ms 前沿用启动电流，降流结束后按放电终止处理。反馈周期为仿真时间。</p></section>`
}

export function feedbackPlots(r, j, host, time, pick) {
  const x = r.time_s.map((v) => v * 1000)
  const current = (arr) => arr.map((v, i) => (r.time_s[i] > r.metrics.end_s ? null : v / 1000))
  const ip = [['目标', blue, current(r.Ip_A)]]
  const axis = [['目标', blue, r.axisFrames.map((s) => s.targetR_m)]]
  if (r.baseline) {
    ip.push(['无外环', purple, current(r.baseline.simulatedIp_A)])
    axis.push(['无外环', purple, r.baseline.axisFrames.map((s) => s.R_m)])
  }
  const label = r.loop === 'feedback' ? '闭环' : '无外环'
  ip.push([label, '#c94728', current(r.simulatedIp_A)])
  axis.push([label, '#c94728', r.axisFrames.map((s) => s.R_m)])
  const name = r.coilNames[j]
  const changes = r.correction_A.map((row) => row[j] / 1000)
  const third =
    r.loop === 'feedback'
      ? {
          title: name + ' 指令修正',
          quantity: 'ΔI',
          unit: 'kA',
          x,
          series: [['修正后指令 − 前馈', green, changes]],
        }
      : {
          title: name + ' 电源跟踪',
          quantity: 'I',
          unit: 'kA',
          x,
          series: [
            ['前馈', blue, r.feed_A.map((row) => row[j] / 1000)],
            ['仿真电流', green, r.current_A.map((row) => row[j] / 1000)],
          ],
        }
  return mountPlots(
    host,
    [
      { title: '等离子体电流 Ip', quantity: 'Ip', unit: 'kA', x, series: ip, dashes: ['6 3'] },
      {
        title: '磁轴位置 R · 30 ms 采样',
        quantity: 'R',
        unit: 'm',
        x: r.axisFrames.map((s) => s.time_s * 1000),
        series: axis,
        dashes: ['6 3'],
      },
      third,
    ],
    time * 1000,
    pick,
  )
}
