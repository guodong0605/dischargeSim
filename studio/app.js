import { makeDraft, replaceNode, solvedNode } from './keyframes.js'
import { currentKA, numericValue, enableNumericEditing } from './numbers.js'
import { parameterViews } from './parameters.js'
import { powerControls, powerView, powerWaveform } from './power.js'
import { describe } from './shape.js'
import { foldGroup, bindFolds, greenControls, bindGreens, bindWallOptions } from './physics.js'
import { profileView } from './profile-editor.js'
import { compareTargets, openDesigner, runDesign, showFrame, playback } from './designer.js'
import {
  initTimeline,
  stageControls,
  stageView,
  transferButtons,
  applyXL,
  showPulseFrame,
} from './timeline.js'
import {
  fieldControls,
  fieldSources,
  fieldSourceSummary,
  bindDrives,
  nullOptions,
  togglePair,
  coilChoices,
  toggleCoil,
  diagnosticPlots,
  inversePlots,
  shotPlots,
  mountPlots,
  sourceText,
} from './panels.js'
import {
  blue,
  green,
  orange,
  ink,
  purple,
  esc,
  fmt,
  legend,
  divertorDetail,
  xRole,
  crossSection,
  bindLayers,
  coreView,
  rangeForm,
  zoom,
  wallColor,
} from './plot.js'
const $ = (id) => document.getElementById(id)
const modules = {
  mesh: ['参数信息', 'M3 3h18v18H3zM9 3v18M15 3v18M3 9h18M3 15h18'],
  field: ['电磁响应', 'M2 12h4l3-9 5 18 3-9h5'],
  shot: ['真空室涡流', 'M2 8q5-6 10 0t10 0M2 14q5-6 10 0t10 0M2 20q5-6 10 0t10 0'],
  null: ['零场设计', 'M12 2v6m0 8v6M2 12h6m8 0h6M20 12a8 8 0 1 0-16 0 8 8 0 1 0 16 0'],
  fixed: ['固定边界', 'M4 9V4h5m6 0h5v5M4 15v5h5m11-5v5h-5M17 12a5 6 0 1 1-10 0 5 6 0 0 1 10 0'],
  free: ['自由边界', 'M5 7C5-1 20 3 19 12S5 25 5 17Z M9 10C9 5 16 8 15 12S9 19 9 14Z'],
  ip: ['Ip 波形', 'M2 20h20M2 20V4m1 13h2l4-11h6l5 11h2'],
  power: ['电源仿真', 'M14 2L4 14h7l-1 8 10-13h-7z'],
  inverse: ['单时刻反演', 'M16 16l6 6M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0M7 10h6m-3-3v6'],
}
let base
export function start(setup) {
  enableNumericEditing()
  base = setup
  ;({ machine, case: work, defaults } = clone(base))
  // 普通链接沿用数据库输入。只有显式指定 startup=1 才载入原始电压的启动反演方案。
  if (location.hash === '#inverse') {
    const search = new URLSearchParams(location.search)
    const shot = Number(search.get('shot')),
      ms = Number(search.get('ms'))
    if (Number.isInteger(shot) && shot > 0 && search.has('ms') && Number.isFinite(ms))
      Object.assign(defaults.inverse, { shot, time_s: ms / 1000 })
    if (search.get('startup') === '1')
      Object.assign(defaults.inverse, {
        source: 'mds',
        compensate: true,
        plasma_drive: false,
        startup_fit: true,
      })
  }
  cases = isolatedCases()
  parameters = parameterViews(base, download, useShot)
  // 同一浏览器标签内直接打开 #diagnostics 或 #field 时，页面不会自动重新加载。
  window.addEventListener('hashchange', showAddress)
  showAddress()
}
function showAddress() {
  const page = location.hash.slice(1)
  select(Object.hasOwn(modules, page) ? page : 'mesh')
  if (['diagnostics', 'shots'].includes(page)) parameters.show(page)
}
// 标定表和通道表可以分别带入炮号和测点，确认时间范围后再连接数据库。
function useShot(shot, sensor) {
  const options = defaults.shot
  if (shot) {
    options.shot = shot
    options.source = 'archive'
    options.plasma_drive = false
    options.time_s = 0
    delete options.exclude_s
    delete options.window_s
    delete options.waveform
    Object.assign(options, {
      start_s: base.defaults.shot.start_s,
      end_s: base.defaults.shot.end_s,
      sample_Hz: base.defaults.shot.sample_Hz,
    })
  }
  if (sensor) options.sensor = sensor
  delete options.calibration
  select('shot', false)
  $('center').innerHTML =
    '<div class="top"><h2>壁面环向电流密度</h2><small>尚未取数</small></div>' +
    crossSection(machine, work, 'preview', {}, { currents_A: {} })
  $('right').style.opacity = 1
  $('right').innerHTML = section(
    '待计算 · #' + esc(options.shot),
    note('已选择 ' + options.sensor + '。请核对时间范围，点击“计算涡流”读取数据。'),
  )
}
let machine, work, defaults
let task = 'free',
  q,
  runID = 0,
  last,
  request
// 装置全局共用，工况在每个面板各自保存。只有点击“回代”才把电流传给自由边界。
let cases = {}
const isolatedCases = () =>
  Object.fromEntries(Object.keys(modules).map((k) => [k, structuredClone(base.case)]))
const sensorNames = () => [...machine.probes, ...machine.loops].map((p) => p.name)
const clone = structuredClone
function setStatus(s, warn = false) {
  $('status').textContent = s
  $('status').className = warn ? 'warn' : ''
}
// 仅保留本轮调剖面前的参照解。切换模块或修改主工况时清空，不进入计算请求。
let profileReference = null,
  clearProfile = null
// 波形与平衡使用同一套表单。耗时计算允许中止，改动参数后不再回放旧磁面。
// Ip 关键时刻只保存输入，不共享固定边界、零场面板中用户的独立工况。
// 当前编辑使用副本，未确认时取消，或切到别的面板，都不写入波形。
let activeStage = null
let stageUndo = null
let draft = null
function changeStages(items, id) {
  const timeline = defaults.ip.timeline
  stageUndo = { items: timeline.keyframes, id: activeStage }
  if (items) timeline.keyframes = items
  else delete timeline.keyframes
  activeStage = id
  select('ip')
}

function undoStages() {
  const saved = stageUndo
  if (!saved) return
  if (saved.items) defaults.ip.timeline.keyframes = saved.items
  else delete defaults.ip.timeline.keyframes
  stageUndo = null
  activeStage = saved.id
  select('ip')
}

function editorActions() {
  return {
    active: activeStage,
    selected: (id) => {
      activeStage = id
    },
    undo: stageUndo ? undoStages : null,
    commit: changeStages,
    edit(items, node, stages) {
      draft = makeDraft(items, node, stages, defaults, base, cases.ip)
      select(draft.task)
    },
  }
}

// 修改输入后必须重新求解，再将真实的控制点、剖面和线圈总电流写入当前时刻。
function updateDraft(r) {
  const button = $('acceptStage')
  if (!button) return
  const ok = Boolean(r && (task === 'null' || (r.converged && r.betaFit?.matched !== false)))
  button.textContent = !r && last ? '请先运行计算' : '确认并返回 Ip 波形'
  button.disabled = !ok
  button.title = ok ? '保存到此关键时刻并重新计算波形' : '请先用当前参数完成求解'
}
function showDraft() {
  const bar = $('stageDraft')
  bar.hidden = !draft
  $('settings').disabled = Boolean(draft)
  $('reset').textContent = draft ? '重置草稿' : '重置'
  if (!draft) {
    bar.replaceChildren()
    return
  }
  const n = draft.node
  const fixed = task === 'fixed'
  bar.innerHTML = `<div><strong>${esc(n.label)} · ${fmt(1000 * n.time_s, 6)} ms</strong><button id="cancelStage" class="link">取消</button></div>
  <p>${fixed ? 'Ip ' + fmt(n.Ip_A / 1000, 6) + ' kA · 保存目标边界与拟合电流' : n.id === 'pre' ? '保存预充磁使用的零场基准' : '仅保存此时刻的零场设置'}</p>
  ${fixed ? '<button id="stageShape">编辑 LCFS、X 点与打击点</button>' : ''}
  <button class="primary" id="acceptStage" disabled>确认并返回 Ip 波形</button>`
  if (fixed) $('stageShape').onclick = () => $('editShape').click()
  $('cancelStage').onclick = () => {
    draft = null
    select('ip')
  }
  $('acceptStage').onclick = () => {
    if (!last || !draft || last.task !== task || $('acceptStage').disabled) return
    const saved = solvedNode(draft, work, q, last.result)
    const items = replaceNode(draft.items, saved)
    draft = null
    changeStages(items, saved.id)
  }
}

function pulseControls(entry = null) {
  if (task !== 'ip' || !$('solveEvolution')) return
  const button = $('solveEvolution')
  const controller = entry?.controller
  button.disabled = Boolean(entry && !controller)
  button.textContent = controller ? '停止演化' : '计算平衡演化'
  button.onclick = () => {
    if (controller) controller.abort()
    else if ($('controls').reportValidity()) calculate(false, true)
  }
  const start = q.timeline.keyframes?.find((n) => n.id === 'start')
  const ownsStart = start && start.source !== 'base' && start.source != null
  for (const input of $('controls').querySelectorAll('[data-i]')) {
    const key = bindings[input.dataset.i].key
    if (
      ownsStart &&
      ['startup', 'seed_A', 'ec_reference', 'seed_radius_m', 'ec_frequency_GHz', 'ec_BtR_Tm'].includes(key)
    ) {
      input.disabled = true
      input.title = '启动平衡已单独保存。选中 0 ms，在时刻设置中恢复原始参考后可修改。'
      continue
    }
    if (['seed_A', 'ec_reference', 'seed_radius_m'].includes(key))
      input.disabled =
        q.timeline.startup !== 'ecrh' || (key === 'seed_radius_m' && q.timeline.ec_reference !== 'fit')
    if (['ec_frequency_GHz', 'ec_BtR_Tm'].includes(key))
      input.disabled = q.timeline.startup !== 'ecrh' || q.timeline.ec_reference !== 'resonance'
    if (key === 'cs_reset_s') input.disabled = q.cs_mode !== 'flux'
    if (['limiter_null', 'flat_null'].includes(key)) input.disabled = q.cs_mode === 'flux'
    if (key === 'eddy_trim' || key === 'wall_preview') input.disabled = q.wall_drive === 'off'
    if (key === 'trim_limit_A') input.disabled = !q.eddy_trim || q.wall_drive === 'off'
  }
}
function invalidate(fromSlider = false) {
  updateDraft()
  if (task === 'power') {
    $('center').inert = $('right').inert = true
    const running = latest.get('power')
    if (running && !running.ready) running.controller?.abort()
  }
  if (fromSlider !== true && clearProfile) {
    profileReference = null
    clearProfile()
  }
  if (task === 'fixed') updateFittedCurrents()
  if (task === 'ip') {
    const previous = latest.get('ip')
    if (previous && !previous.ready) previous.controller?.abort()
    $('right').inert = true
    pulseControls()
  }
  runID++
  last = null
  $('download').disabled = true
  $('run').disabled = false
  setStatus('参数已变更 · 待计算', true)
  $('center').style.opacity = 0.48
  $('right').style.opacity = 0.48
}
function group(label, body) {
  if (['field', 'shot', 'inverse', 'fixed', 'free', 'ip', 'power'].includes(task))
    return foldGroup(label, body)
  return `<fieldset><legend>${label}</legend>${body}</fieldset>`
}
let syncWall
function note(s) {
  return `<p>${esc(s)}</p>`
}
let bindings = []
// 每个控件只改当前模块的参数或工况，单位换算在输入边界完成。
function control(obj, key, title, scale = 1, list = null) {
  const id = bindings.length
  bindings.push({ obj, key, scale })
  const v = obj[key]
  let el
  if (list) {
    el = `<select aria-label="${esc(title)}" data-i="${id}">${list
      .map((item) => {
        const [value, label] = Array.isArray(item) ? item : [item, item]
        return `<option value="${esc(value)}" ${value === v ? 'selected' : ''}>${esc(label)}</option>`
      })
      .join('')}</select>`
  } else if (typeof v === 'boolean') el = `<input type="checkbox" data-i="${id}" ${v ? 'checked' : ''}>`
  else {
    const exact =
      ['shot', 'nx', 'nz', 'factor', 'probe_n', 'steps', 'ec_BtR_Tm'].includes(key) ||
      String(key).endsWith('_s')
    const fixedCurrent = task === 'fixed' && obj === work.currents_A
    const attrs = exact ? `value="${fmt(v * scale, 9)}"` : numericValue(v * scale, fixedCurrent)
    el = `<input type="number" step="any" required data-i="${id}" ${attrs}>`
  }
  return `<label class="row">${esc(title)}${el}</label>`
}
// 勾选框只控制截面图层，不改变数值网格。下拉框放在对应的局部放大图旁。
function meshLayers(keys) {
  return `<div class="mesh-layers">${keys
    .map(
      ([key, label]) =>
        `<label><input type="checkbox" data-layer="${key}" ${q.show[key] ? 'checked' : ''}>${label}</label>`,
    )
    .join('')}</div>`
}

// 拟合电流只在这里显示，不注册为表单输入。重新拟合时仍使用用户指定的参考电流。
function currentControls() {
  const names = Object.keys(work.currents_A)
  const inputs =
    '<div class="currents">' +
    names.map((name) => control(work.currents_A, name, name, 0.001)).join('') +
    '</div>'
  if (task === 'free')
    return group('线圈电流 · kA', note('输入框显示两位有效数字，点击可查看完整数值。') + inputs)

  const values = names
    .map(
      (name) =>
        `<div class="row">${esc(name)}<output data-fitted="${esc(name)}" aria-label="${esc(name)} 拟合后电流（kA）">—</output></div>`,
    )
    .join('')
  const replay = draft
    ? ''
    : '<button type="button" id="replayFit" data-replay-fixed disabled>用这组电流回算自由边界 →</button>'
  return (
    foldGroup(
      '拟合后线圈电流 · kA',
      `<div class="currents fit-values">${values}</div>` + replay,
      true,
      'fitted-currents',
    ) +
    foldGroup(
      '拟合前参考电流 · kA',
      note('拟合时以这些电流为参考，未参与拟合的线圈保持原值。') + inputs,
      false,
      'reference-currents',
    )
  )
}

// 修改参数、开始计算或未收敛时清空读数，同时禁止从任一入口传递旧解。
function updateFittedCurrents(result) {
  const currents = result?.converged ? result.currents_A : null
  for (const field of $('controls').querySelectorAll('[data-fitted]')) {
    const value = currents ? currents[field.dataset.fitted] / 1000 : null
    field.value = currentKA(value)
    field.title = currents ? value + ' kA' : '等待当前工况收敛'
  }
  for (const button of document.querySelectorAll('[data-replay-fixed]')) {
    button.disabled = !currents
    button.onclick = currents ? replayFixed : null
  }
}

function replayFixed() {
  const r = last?.result
  if (task !== 'fixed' || draft || !r?.converged) return
  // 直接传递收敛解的安培值，不从页面上经过舍入的 kA 读数反算。
  cases.free = clone(work)
  cases.free.currents_A = clone(r.currents_A)
  cases.free.boundary = clone(r.boundary.slice(0, -1))
  // 未提交的自由边界 βₚ 目标会触发二次剖面拟合，覆盖刚传来的压力项权重。
  delete defaults.free.target_betap
  defaults.free.target_surfaces = r.layers
    ? { closed: r.layers.closed, closedLevels: r.layers.closedLevels }
    : null
  defaults.free.targets = r.controls.filter((p) => p.kind !== 'lcfs')
  defaults.free.compare_target = true
  select('free')
}

function form() {
  bindings = []
  const c = (key, title, scale, list) => control(q, key, title, scale, list)
  const channels = () => c('sensor', '查看通道', 1, sensorNames())
  const p = work.plasma
  let s = ''
  if (task === 'mesh') {
    s =
      group('真空室', c('segment_m', '涡流单元长度上限 · mm', 1000)) +
      group('磁体线圈', c('factor', '线圈加密倍数') + note('两个方向同时加密，总匝数不变。')) +
      group(
        '磁场区域',
        c('nx', 'X 方向格点数') +
          c('nz', 'Z 方向格点数') +
          meshLayers([['grid', '显示矩形网格']]) +
          '<div id="gridInfo" class="grid-info"></div>',
      ) +
      group(
        '诊断剖分',
        c('probe_n', '探针每边点数') +
          meshLayers([
            ['MPT', 'MPT'],
            ['MPN', 'MPN'],
            ['FLUX', 'FLUX'],
          ]),
      )
  }
  if (task === 'field') {
    if (q.source === 'mds') q.source = 'raw'
    // 旧请求只有 compare 和 source。多来源请求由复选框维护，不触发多次重复下载。
    q.sources ??= q.compare ? [q.source] : []
    q.compare = q.sources.length > 0
    s =
      group(
        '实验数据',
        c('shot', '炮号') +
          c('time_s', '取样时刻 · ms', 1000) +
          c('average_s', '平均窗口 · ms', 1000) +
          fieldSources(q.sources) +
          '<div class="drive-actions">' +
          '<button id="loadDrive" type="button">载入实测电流并对比</button>' +
          '<button id="reloadShot" type="button" class="link">重新取数</button></div>' +
          '<p id="sourceNote"></p>',
      ) +
      greenControls(base.greenGroups, defaults.mesh) +
      foldGroup('线圈电流设置', fieldControls(machine, work.currents_A))
  }
  if (task === 'shot' || task === 'inverse') {
    const options =
      task === 'inverse'
        ? [
            ['database', '数据库通道'],
            ['magfield', 'magfield.mat'],
            ['mds', '原始电压计算'],
            ['archive', '本地归档'],
          ]
        : [
            ['archive', '本地归档'],
            ['mds', 'MDSplus'],
          ]
    if (q.waveform) options.push(['waveform', '自定义波形'])
    s =
      group(
        '放电数据',
        c('source', '数据源', 1, options) +
          c('shot', '炮号') +
          (task === 'shot'
            ? c('start_s', '开始 · ms', 1000) +
              c('end_s', '结束 · ms', 1000) +
              (q.source === 'waveform' && !q.sample_Hz
                ? note('使用原始采样时刻。')
                : c('sample_Hz', '采样率 · Hz', 1, [100, 200, 500, 1000])) +
              channels()
            : c('time_s', '选定时刻 · ms', 1000)) +
          note(
            task === 'inverse'
              ? '按指定时刻取单点。magfield.mat 取归档中最近的采样点，保留文件时间。'
              : q.source === 'archive'
                ? '优先读取本地归档，缺失时按配置查询 MDSplus。'
                : '请核对该炮的接线、通道系数和首尾基线。',
          ),
      ) +
      group(
        '真空室模型',
        c('order', '保留模态数', 1, [24, 64, 100]) +
          note('每个模态代表一种壁电流分布及其衰减时间。保留越多，能描述的变化越细。') +
          (task === 'inverse' ? c('compensate', '扣除壁响应') : '') +
          c('plasma_drive', '加入等离子体磁链') +
          '<p id="wallHint"></p>' +
          (task === 'inverse'
            ? '<button type="button" class="link" id="prepareFlux">从 EFIT 准备壁磁链</button><div id="fluxStatus" role="status"></div>'
            : ''),
      )
    if (task === 'shot') s += note('点击曲线移动时间参考线。按通电前的完整波形计算，再截取显示区间。')
    if (task === 'inverse') {
      const windowMs = q.startup_window_ms || [-105, -85]
      s += foldGroup(
        '启动期反演 · 试验',
        c('startup_fit', '联合拟合涡流') +
          c('startup_prior_kA', '修正尺度 · kA') +
          c('startup_background', '背景处理', 1, [
            ['weight', '只调整权重'],
            ['none', '不使用背景'],
            ['cs', '按 CS 扣除（对照）'],
          ]) +
          note(
            '保持实测 Ip，校正涡流模态 ' +
              (q.startup_modes || [1, 2, 3]).join('、') +
              '。尺度越大，允许的修正越大。背景窗为 ' +
              windowMs.join(' 至 ') +
              ' ms。启动反演需要扣除壁响应。',
          ),
        q.startup_fit,
      )
      s += group(
        '单帧拟合',
        c('ec_check', '低电流磁测核对') +
          note(
            'EC 启动时沿用实测 Ip。低于 ' + fmt(q.min_ip_A / 1000) + ' kA 时可只拟合磁测量，不输出 LCFS。',
          ) +
          c('sigma_T', '探针权重尺度 · mT', 1000) +
          c('sigma_Wb', '磁通权重尺度 · mWb', 1000) +
          c('smoothing', '初值平滑系数') +
          c('robust_scale', '降权尺度 · σ') +
          note('填 0 关闭降权。残差达到设定尺度时，权重约为 0.5。') +
          c('ridge', '剖面正则系数') +
          c('steps', '最大迭代次数'),
      )
    }
  }
  if (task === 'null') {
    const controls = coilChoices(nullOptions(machine, q, base.defaults.null), q)
    if (q.radius_m) {
      q.width_m = q.height_m = 2 * q.radius_m
      delete q.radius_m
    }
    s =
      group(
        '矩形目标区',
        control(q.center, 0, '中心 R · m') +
          control(q.center, 1, '中心 Z · m') +
          c('width_m', '长 ΔR · m') +
          c('height_m', '宽 ΔZ · m'),
      ) +
      group(
        '电流约束',
        Object.keys(q.fixed_A)
          .map((n) => control(q.fixed_A, n, n + ' 固定值 · kA', 0.001))
          .join('') +
          c('min_A', 'PF 最小 |I| · kA', 0.001) +
          c('max_A', 'PF 最大 |I| · kA', 0.001),
      ) +
      group('对称设置', controls.symmetry) +
      group('启用线圈', controls.enabled + note('已勾选等流约束的两只线圈同步启用或关闭。'))
  }
  if (['free', 'fixed'].includes(task)) {
    s =
      group(
        '等离子体',
        control(p, 'Ip_A', '总电流 Ip · kA', 0.001) +
          control(p, 'R0_m', '参考 R₀ · m') +
          control(p, 'Z0_m', '参考 Z₀ · m') +
          (task === 'free'
            ? control(p, 'a_m', '初始小半径 · m') +
              control(p, 'kappa', '初始伸长比 κ') +
              control(p, 'delta', '初始三角度 δ')
            : c('penalty', '线圈正则系数')),
      ) +
      group(
        '求解设置',
        c('steps', '最大迭代次数') +
          note('迭代次数为 1 至 1000 的整数。增大上限只允许多迭代，不改变物理模型。'),
      )
    if (task === 'fixed')
      s += group(
        '目标边界',
        '<button type="button" id="editShape">编辑 LCFS、X 点与打击点</button>' +
          c('independent', 'PF 各自独立拟合') +
          note('逐点微调默认显示 8 个轮廓点，可展开打击点和次级 X 点。') +
          '<p id="pfGroups">' +
          esc(pfCoupling(q)) +
          '</p>',
      )
    if (task === 'free') s += control(q, 'compare_target', '与工况目标边界比较')
    s = c('trace', '显示中间迭代过程') + s + currentControls()
  }
  if (task === 'ip')
    s =
      '<a class="ip-guide" href="/ip-guide.html" target="_blank" rel="noopener">Ip 波形设计参数说明 ↗</a>' +
      group(
        '电流时序',
        c('target_A', '目标电流 · kA', 0.001) +
          c('rise_s', '平顶起点 · ms', 1000) +
          c('flat_s', '平顶 · ms', 1000) +
          c('fall_s', '降流 · ms', 1000),
      ) +
      (q.staged ? stageControls(q, control, group, note) : '') +
      group(
        '集总参数',
        c('L_H', 'Lp · μH', 1e6) +
          c('R_ohm', 'Rp · μΩ', 1e6) +
          note('Lp 和 Rp 为集总估计值。按伏秒反算时两者都影响 CS 电流。未校核各路电源电压。'),
      )
  if (task === 'power') s = powerControls(q, defaults.ip, machine, base.power, control, group)
  const guides = {
    mesh: ['field', '装置与诊断几何', 's711'],
    field: ['field', '电磁场计算'],
    shot: ['field', '真空室涡流', 's715'],
    null: ['null', '零场计算'],
    free: ['free', '自由边界平衡'],
    fixed: ['fixed', '固定边界平衡'],
  }
  if (guides[task]) {
    const [page, label, anchor] = guides[task]
    const href = '/' + page + '-guide.html' + (anchor ? '#' + anchor : '')
    s = `<a class="ip-guide" href="${href}" target="_blank" rel="noopener">${label}说明 ↗</a>` + s
  }
  $('controls').innerHTML = s
  // 附件只从本地加载。未配置时隐藏入口，计算模块仍可独立使用。
  for (const link of $('controls').querySelectorAll('a.ip-guide')) {
    if (!base.attachments.includes(link.pathname)) link.remove()
  }
  if ($('xptPreset')) $('xptPreset').hidden = !base.attachments.includes('/examples/keyframes-xpt.json')
  bindFolds($('controls'), task)
  if (draft && task === 'fixed') {
    const ipIndex = bindings.findIndex((v) => v.key === 'Ip_A')
    const input = $('controls').querySelector('[data-i="' + ipIndex + '"]')
    input.readOnly = true
    input.title = '由 Ip 波形的关键时刻指定，修改电流请先返回时刻设置'
  }
  syncWall = ['shot', 'inverse'].includes(task)
    ? bindWallOptions(task, q, base, bindings, machine, invalidate)
    : null
  if (task === 'field') bindGreens(machine, defaults.mesh, base, () => latest.delete('inverse'))
  if (task === 'fixed')
    $('editShape').onclick = () =>
      openDesigner(machine, work, q, base.divertor, () => {
        profileReference = null
        form()
        calculate()
      })
  if (task === 'ip' && q.staged) {
    $('xptPreset').onclick = async () => {
      if (q.timeline.keyframes && !confirm('载入 XPT 示例会替换当前关键时刻。继续载入？')) return
      const panel = q
      try {
        const response = await fetch('/examples/keyframes-xpt.json')
        if (!response.ok) throw Error('请重新启动当前目录下的本地服务')
        const sample = await response.json()
        if (task !== 'ip' || q !== panel) return
        // 示例只替换本面板的时序。沿用当前装置、网格和独立零场设置。
        defaults.ip = { ...clone(base.defaults.ip), ...sample.params }
        delete defaults.ip.evolution
        activeStage = stageUndo = null
        select('ip')
      } catch (error) {
        if (q === panel) setStatus('未能加载示例 · ' + error.message, true)
      }
    }
    $('xlPreset').onclick = () => {
      if (q.timeline.keyframes && !confirm('载入 XL 示例会替换当前关键时刻。继续载入？')) return
      delete q.timeline.keyframes
      activeStage = stageUndo = null
      applyXL(q)
      form()
      calculate()
    }
    pulseControls()
  }
  if (task === 'ip')
    for (const button of $('controls').querySelectorAll('[data-clear]'))
      button.onclick = () => {
        const key = button.dataset.clear
        delete q.timeline[key + '_case']
        q.timeline[key + '_scale'] = base.defaults.ip.timeline[key + '_scale']
        form()
        invalidate()
      }
  if (task === 'field') {
    bindDrives($('controls'), work.currents_A, invalidate, calculate)
    const boxes = [...$('controls').querySelectorAll('[data-field-source]')]
    function updateSelection() {
      q.sources = boxes.filter((box) => box.checked).map((box) => box.dataset.fieldSource)
      q.compare = q.sources.length > 0
      q.source =
        ['magfield', 'database', 'raw', 'archive'].find((source) => q.sources.includes(source)) || 'database'
      $('loadDrive').disabled = $('reloadShot').disabled = !q.compare
      $('sourceNote').textContent = !q.compare
        ? '勾选实测来源后可对比。窗口填 0 取单点。'
        : q.source === 'magfield'
          ? '以 Mag 的采样时刻和电流为准。窗口填 0 取最近点。'
          : '窗口填 0 取单点。仅原始电压使用诊断表中的 k。'
      $('selectSources').textContent = boxes.slice(0, 3).every((box) => box.checked) ? '清除三项' : '全选三项'
      $('run').textContent = q.compare ? '按设定电流对比' : '运行计算'
    }
    for (const box of boxes)
      box.onchange = () => {
        updateSelection()
        invalidate()
      }
    $('selectSources').onclick = () => {
      const main = boxes.slice(0, 3)
      const enable = main.some((box) => !box.checked)
      for (const box of main) box.checked = enable
      updateSelection()
      invalidate()
    }
    updateSelection()
    $('zero').onclick = () => {
      for (const name in work.currents_A) work.currents_A[name] = 0
      form()
      calculate()
    }
    $('loadDrive').onclick = () => {
      if (!$('controls').reportValidity()) return
      q.compare = true
      q.use_measured = true
      form()
      calculate()
    }
    $('reloadShot').onclick = () => {
      if (!$('controls').reportValidity()) return
      q.compare = true
      q.refresh = true
      form()
      calculate()
    }
  }
}
$('controls').oninput = (e) => {
  if (task === 'null' && e.target.matches('[data-enable],[data-pair]')) {
    const { enable, pair } = e.target.dataset
    if (enable) toggleCoil(q, enable, e.target.checked)
    else togglePair(q, nullOptions(machine, q, base.defaults.null).pairs[Number(pair)], e.target.checked)
    for (const item of $('controls').querySelectorAll('[data-enable]'))
      item.checked = q.enabled.includes(item.dataset.enable)
    invalidate()
    return
  }
  const layer = e.target.dataset.layer
  if (task === 'mesh' && layer) {
    q.show[layer] = e.target.checked
    if (last) {
      request.params.show = clone(q.show)
      render(last.result, last.seconds)
    }
    return
  }
  const b = bindings[e.target.dataset.i]
  if (!b) return
  const old = b.obj[b.key]
  b.obj[b.key] =
    e.target.type === 'checkbox'
      ? e.target.checked
      : typeof old === 'number'
        ? Number(e.target.value) / b.scale
        : e.target.value
  if (task === 'ip' && b.key === 'startup') {
    const start = q.timeline.keyframes?.find((n) => n.id === 'start')
    if (start && ['辅助启动', '击穿零场'].includes(start.label))
      start.label = b.obj.startup === 'ecrh' ? '辅助启动' : '击穿零场'
  }
  if (task === 'power' && ['model', 'voltage', 'loop'].includes(b.key)) form()
  if (task === 'fixed' && b.key === 'independent') $('pfGroups').textContent = pfCoupling(b.obj)
  if (syncWall) syncWall()
  invalidate()
  if (task === 'mesh') $('gridInfo').textContent = ''
}
function pfCoupling(options) {
  return options.independent ? '上下两端可取不同电流。' : options.groups.map((a) => a.join(' = ')).join('，')
}
const mul = (arr, x = 1000) => arr.map((v) => (v == null ? null : v * x))
const seq = (n) => Array.from({ length: n }, (_, i) => i + 1)
const section = (name, html) => `<div><h3>${name}</h3>${html}</div>`
function metrics(items) {
  return (
    '<div class="metrics">' +
    items
      .map(
        ([name, x, u = '', hint]) =>
          `<div${hint ? ` title="${esc(hint)}"` : ''}><small>${esc(name)}</small><b>${esc(x)}<em>${u}</em></b></div>`,
      )
      .join('') +
    '</div>'
  )
}
function table(head, rows) {
  return `<table><thead><tr>${head.map((x) => `<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.map((row) => '<tr>' + row.map((v) => `<td>${esc(v)}</td>`).join('') + '</tr>').join('')}</tbody></table>`
}
function coilTable(r) {
  if (task === 'fixed') {
    const names = q.groups.flat()
    const changes = names.map((name) => {
      const before = work.currents_A[name] / 1000,
        after = r.currents_A[name] / 1000
      return [name, currentKA(before), currentKA(after), currentKA(after - before)]
    })
    const unchanged = Object.keys(r.currents_A)
      .filter((name) => !names.includes(name))
      .map((name) => name + ' ' + currentKA(r.currents_A[name] / 1000))
    return `<div><details class="difference-table" open><summary>参考与拟合电流对照 · kA</summary>
      <div id="fitCurrents">${table(['线圈', '参考值', '拟合后', '变化量'], changes)}</div>
      ${unchanged.length ? note('沿用参考值　' + unchanged.join(' · ')) : ''}
      </details></div>`
  }
  return section(
    '线圈电流',
    table(
      ['线圈', '电流 / kA', '上限 / kA'],
      machine.coils
        .filter(
          (v) =>
            task !== 'null' ||
            !machine.null_coils ||
            machine.null_coils.includes(v.name) ||
            Object.hasOwn(q.fixed_A, v.name),
        )
        .map((v) => [v.name, fmt(r.currents_A[v.name] / 1000, 4), fmt(v.max_A / 1000)]),
    ),
  )
}
// 额外磁零点用于判断偏滤器局部结构。反演结果和归档按各自的磁通跨度比较。
function divertorPanel(r) {
  const points = r.divertorNulls
  const ref = r.reference?.divertorNulls || []
  const buttons = ref.length
    ? `<div class="null-buttons" aria-label="局部磁面来源">
    <button type="button" aria-pressed="true" data-view="solution">反演</button>
    <button type="button" aria-pressed="false" data-view="reference">EFIT</button>
    <button type="button" aria-pressed="false" data-view="both">叠加</button></div>`
    : ''
  function pointTable(mode, data) {
    const compare = mode === 'both'
    const cols = compare ? ['EFIT ψN', '偏差 mm'] : ['距 ψN=1 (mm)']
    const headers = [mode === 'reference' ? 'EFIT 点' : '反演点', 'R (m)', 'Z (m)', 'ψN', ...cols]
    const rows = data.map((p) => [
      (p.side === 'upper' ? '上 · ' : '下 · ') + xRole(p),
      ...p.point_m.map((v) => fmt(v, 4)),
      fmt(p.psiN, 5),
      ...(compare
        ? [fmt(p.efitPsiN, 5), fmt(p.efitDistance_m * 1000, 1)]
        : [p.edgeGap_m == null ? '—' : fmt(p.edgeGap_m * 1000, 1)]),
    ])
    const desc = compare
      ? '紫色虚线和叉号为 EFIT，偏差为同侧对应点的距离。'
      : '距离取到真空室内最近一条 ψN = 1 等值线的直线距离。'
    return `<div data-table="${mode}"><div class="null-table">${table(headers, rows)}</div>${note(desc)}</div>`
  }
  const xpt = [...points, ...ref].some((p) => p.role === 'secondary')
  return `<div id="divertorPanel" data-mode="solution">
    <div class="pair"><h3>${xpt ? 'XPT 核对 · ' : ''}偏滤器局部磁面</h3>${buttons}</div>
    ${divertorDetail(machine, r)}
    <details class="difference-table"><summary>查看鞍点坐标与磁通</summary>
    <label class="edge-only"><input type="checkbox" id="edgeOnly">仅画 ψN = 1 等值线，保留鞍点</label>
    ${pointTable('solution', points)}
    ${ref.length ? pointTable('reference', ref) + pointTable('both', points) : ''}
    ${note('主图红线止于首次靶板交点。细线取其他鞍点的磁通，与主边界不一定连通。')}
    </details>
    </div>`
}
// 实测 Ip 是电流剖面的积分约束。未收敛时不把初值的磁轴或积分当成反演结果。
function inverseSummary(r) {
  const ok = r.converged
  const types = { limiter: '限制器', 'single-null': '单零偏滤器', 'double-null': '双零偏滤器' }
  let shape = ok ? types[r.type] || '位形未确认' : '位形未确认'
  if (ok && r.type === 'single-null' && r.xpoints?.length)
    shape = r.xpoints[0][1] < r.axis[1] ? '下单零偏滤器' : '上单零偏滤器'
  const state = ok ? '已收敛' : r.lowCurrentCheck ? '低电流 · 仅磁测拟合' : '未收敛 · 仅磁测拟合'
  // 半径和拉长比取自本次反演的闭合 LCFS，不计开放的偏滤器腿。
  const lcfs = ok && r.boundary?.length ? describe(r.boundary) : null
  const cards = [
    ['磁轴 R', ok ? fmt(r.axis[0], 4) : '—', ok ? 'm' : ''],
    ['磁轴 Z', ok ? fmt(r.axis[1], 4) : '—', ok ? 'm' : ''],
    ['实测 Ip', fmt(r.measuredIp_A / 1000, 2), 'kA'],
    [
      '反演 Ip',
      ok ? fmt(r.integral_A / 1000, 2) : '—',
      ok ? 'kA' : '',
      '电流密度在截面上的积分，受实测 Ip 约束。',
    ],
    ['Rmin', lcfs ? fmt(lcfs.r0 - lcfs.a, 4) : '—', lcfs ? 'm' : ''],
    ['Rmax', lcfs ? fmt(lcfs.r0 + lcfs.a, 4) : '—', lcfs ? 'm' : ''],
    ['拉长比 κ', lcfs ? fmt(lcfs.kappa, 3) : '—', '', '闭合 LCFS 的高度除以宽度'],
    [
      'q95 · EFIT',
      Number.isFinite(r.reference?.q95) ? r.reference.q95.toFixed(3) : '—',
      '',
      Number.isFinite(r.reference?.q95)
        ? `#${r.reference.shot} · ${fmt(r.reference.time_s * 1000, 3)} ms，使用同帧 EFIT 的 QPSI 在 ψN = 0.95 处线性插值。`
        : '没有可用的同帧 EFIT q95。',
    ],
  ]
  return `<div id="inverseSummary">
    <div class="top"><h2>${shape}</h2><strong class="${ok ? 'good' : 'warn'}" title="${esc(r.reason || '')}">${state}</strong></div>
    ${metrics(cards)}
  </div><section id="inversePlots"></section>
  ${r.history.length ? '<section id="convergenceChart"></section>' : '<p class="empty-history">本帧没有 GS 迭代记录。</p>'}`
}

// 仅在主图存在附加鞍点时，允许单独打开偏滤器局部对照。
function showDivertorDetail(r) {
  const dialog = document.createElement('dialog')
  dialog.className = 'inverse-detail'
  dialog.innerHTML = '<form method="dialog"><button>关闭</button></form>' + divertorPanel(r)
  const panel = dialog.querySelector('#divertorPanel')
  const tabs = panel.querySelectorAll('button[data-view]')
  for (const button of tabs)
    button.onclick = () => {
      panel.dataset.mode = button.dataset.view
      for (const tab of tabs) tab.setAttribute('aria-pressed', String(tab === button))
    }
  dialog.onclose = () => dialog.remove()
  document.body.append(dialog)
  dialog.showModal()
}

function solution(r) {
  const types = {
    limiter: '限制器',
    'single-null': '单零偏滤器',
    'double-null': '双零偏滤器',
    unresolved: '边界未确认',
  }
  const cards = [
    ['积分电流', fmt(r.integral_A / 1000, 2), 'kA'],
    ['迭代轮数', r.history.length],
  ]
  if (r.axis) cards.push(['磁轴 R', fmt(r.axis[0], 4), 'm'], ['磁轴 Z', fmt(r.axis[1], 4), 'm'])
  const state = r.converged ? '已收敛' : '未收敛'
  let s = `<div><div class="top"><h2>${types[r.type] || '目标位形'}</h2><strong class="${r.converged ? 'good' : 'warn'}">${state}</strong></div>`
  s += metrics(cards)
  if (r.xpoints?.length)
    s += note(
      (task === 'fixed' ? '拟合场 X 点' : 'X 点') +
        ' (R, Z) / m　' +
        r.xpoints.map((a) => a.map((v) => fmt(v, 4)).join(', ')).join('　'),
    )
  if (r.reason) s += note(r.reason)
  if (task === 'fixed' || task === 'free') {
    const atLimit = machine.coils.filter(
      (c) => c.max_A > 0 && Math.abs(Math.abs((r.currents_A || work.currents_A)[c.name]) - c.max_A) < 1e-6,
    )
    if (atLimit.length)
      s +=
        '<p class="warn">达到电流上限 · ' +
        atLimit.map((c) => esc(c.name) + ' ' + fmt(c.max_A / 1e3) + ' kA').join('，') +
        '</p>'
  }
  if (task === 'free' && r.iterationMethod)
    s += note(
      (r.iterationMethod === 'anderson' ? 'Anderson 加速' : 'Picard 迭代') +
        ' · 全域磁通相对残差 ' +
        r.fixedPointResidual.toExponential(2),
    )
  if (task === 'fixed' && r.converged && !draft)
    s +=
      '<button class="primary" id="promote" data-replay-fixed>用拟合电流回算自由边界 →</button>' +
      note('传递全部线圈的完整电流值、Ip 和电流剖面参数。目标磁面仅用于对照。')
  s += '</div>'
  if (task === 'fixed') s += coilTable(r)
  if (r.difference)
    s += section(
      'LCFS 与目标边界的距离',
      metrics([
        ['双向 RMS', fmt(r.difference.rms_m * 1000, 2), 'mm'],
        ['最大距离', fmt(r.difference.max_m * 1000, 2), 'mm'],
      ]) +
        (r.surfaceErrors?.length
          ? `<details class="difference-table" id="surfaceComparison"><summary>内磁面对照 · ${r.surfaceErrors.length} 层</summary>
             ${note('按相同的归一化磁通 ψN 比较。磁轴为 0，LCFS 为 1。点击图例可单独查看各组磁面。')}
             ${table(
               ['ψN', '双向 RMS / mm', '最大距离 / mm'],
               r.surfaceErrors.map((v) => [fmt(v.psiN, 4), fmt(v.rms_m * 1000, 3), fmt(v.max_m * 1000, 3)]),
             )}
             </details>`
          : ''),
    )
  if (task === 'fixed' || task === 'free') s += '<section id="profilePanel"></section>'
  // 与编辑器使用同一套 LCFS 极值定义。比较两条实际折线，避免把磁轴当作几何中心。
  if (task === 'free' && r.difference && r.converged) {
    const goal = describe(r.target),
      actual = describe(r.boundary)
    if (goal && actual) {
      const quantities = [
        ['r0', '几何 R₀ / m'],
        ['z0', '几何 Z₀ / m'],
        ['a', '小半径 a / m'],
        ['kappa', '伸长比 κ'],
        ['deltaTop', '上三角形变 δᵤ'],
        ['deltaBottom', '下三角形变 δₗ'],
      ]
      const rows = quantities.map(([key, title]) => [
        title,
        fmt(goal[key], 4),
        fmt(actual[key], 4),
        fmt(actual[key] - goal[key], 4),
      ])
      s += section(
        'LCFS 形状参数',
        '<div id="shapeComparison">' + table(['参数', '目标', '回算', '回算 − 目标'], rows) + '</div>',
      )
    }
  }
  if (task === 'free' && r.difference && q.targets?.length) {
    const rows = compareTargets(machine, q.targets, r)
    s += section(
      'X 点与靶板交点核对',
      rows.length
        ? table(['点', '目标 R, Z / m', '回代 R, Z / m', '差 / mm'], rows) +
            note('在对应靶板上取与目标最近的分离面等磁通交点。未跟踪沿磁力线的首次接触。')
        : note('尚未得到收敛的偏滤器位形。'),
    )
  }
  if (r.history.length) s += '<section id="convergenceChart"></section>'
  if (task === 'fixed')
    s += section(
      '边界等磁通拟合',
      metrics([['磁通极差', fmt(r.spread_Wb_rad * 1e6, 2), 'μWb/rad']]) +
        note('固定域收敛后，仍需将拟合电流代入自由边界，检查实际得到的 LCFS。'),
    )
  if (task === 'fixed' && r.controls?.length)
    s += section(
      '目标点拟合残差',
      note(
        'Δψ 相对加权平均磁通。X 点还应检查局部极向场是否接近零。' +
          (r.controls.some((p) => p.kind === 'secondary')
            ? '次级 X 点的 Δψ 仅供参考，不参与边界等磁通拟合。'
            : ''),
      ) +
        table(
          ['目标点', '权重', 'Δψ / μWb·rad⁻¹', '|Bp| / G'],
          r.controls.map((p, i) => [
            i + 1 + ' ' + { lcfs: 'LCFS', x: 'X 点', secondary: '次级 X 点', strike: '打击点' }[p.kind],
            p.weight,
            fmt(p.delta_Wb_rad * 1e6, 2),
            fmt(Math.hypot(p.Br_T, p.Bz_T) * 1e4, 2),
          ]),
        ),
    )
  return s
}
// 真空室按材料汇总。右侧色块与极向截面使用完全相同的颜色。
function meshSummary(r) {
  const groups = machine.vessel.materials.map((m) => {
    const count = r.cells.filter((cell) => cell.material === m.name).length
    return `<div class="material-line">
      <span><i style="background:${wallColor(m.name)}"></i>${esc(m.name)}</span>
      <span>${count} 个单元</span><span>ρ = ${fmt(m.rho_ohm_m * 1e6)} μΩ·m</span>
    </div>`
  })
  return `<div class="mesh-summary"><div class="pair"><h2>真空室总电阻</h2><small>${r.cells.length} 个涡流单元并联</small></div>
     <div class="resistance">${fmt(r.total_resistance_ohm * 1e6, 3)} <span>μΩ</span></div>
     ${groups.join('')}</div>`
}

function meshDetail(r, key) {
  const probe = key === 'probe'
  const items = probe ? machine.probes : machine.coils
  const name = q[key],
    item = items.find((v) => v.name === name)
  const label = probe ? '磁探针' : '磁体线圈'
  const select = `<select aria-label="${label}局部显示" data-inspect="${key}">${items
    .map(
      (v) =>
        `<option value="${esc(v.name)}" ${v.name === name ? 'selected' : ''}>${esc(v.name)}${probe ? ' · ' + esc(v.group) : ''}</option>`,
    )
    .join('')}</select>`
  const points = r[key + 'Points']
  const color = probe ? (item.group === 'MPT' ? green : purple) : blue
  const dims = `${fmt(item.width * 1000)} × ${fmt(item.height * 1000)} mm`
  const xy = `${fmt(item.r, 4)}, ${fmt(item.z, 4)}`
  const rows = probe
    ? [
        ['宽 × 高', dims],
        ['中心 (X, Z) / m', xy],
        ['敏感轴 θ', fmt(item.theta_deg, 2) + '°'],
        ['采样点', `${q.probe_n} × ${q.probe_n}`],
      ]
    : [
        ['宽 × 高', dims],
        ['中心 (X, Z) / m', xy],
        ['总匝数', item.turns],
        ['细丝数', `${item.nx * q.factor} × ${item.ny * q.factor}`],
      ]
  const details = rows.map(([term, value]) => `<div><dt>${term}</dt><dd>${esc(value)}</dd></div>`).join('')
  return `<div class="inspect"><div class="pair"><h3>${label}剖分</h3>${select}</div>
    <div class="detail-body">${zoom(r[key + 'Outline'], points, color)}
    <dl>${details}</dl></div></div>`
}

function output(r) {
  if (task === 'ip' && r.stages) return ''
  if (task === 'inverse') return inverseSummary(r)
  if (task === 'free' || task === 'fixed') return solution(r)
  if (task === 'mesh') {
    const [left, right, bottom, top] = r.bounds
    $('gridInfo').innerHTML = `<span>X　${fmt(left, 4)} 至 ${fmt(right, 4)} m</span>
       <span>Z　${fmt(bottom, 4)} 至 ${fmt(top, 4)} m</span>
       <span>ΔX　${fmt(r.dx_m * 1000, 2)} mm</span><span>ΔZ　${fmt(r.dz_m * 1000, 2)} mm</span>`
    return meshSummary(r) + meshDetail(r, 'coil') + meshDetail(r, 'probe')
  }
  if (task === 'field' || task === 'shot') return '<section id="plots"></section>'
  if (task === 'null')
    return (
      coreView(r.maps[q.component], q.component) +
      section(
        '目标区残余极向场 |Bp|',
        metrics([
          ['均方根', fmt(r.rms_T * 1e4, 3), 'G'],
          ['最大值', fmt(r.peak_T * 1e4, 3), 'G'],
          ['边界磁通极差', fmt(r.spread_Wb_rad * 1e6, 3), 'μWb/rad'],
        ]) + note('在矩形四边拟合等磁通，另用 41 × 41 个格点检查区内 |Bp|。'),
      ) +
      coilTable(r)
    )
  return (
    section(
      '时序估算',
      metrics([
        ['时长', fmt(1000 * r.time_s.at(-1)), 'ms'],
        ['环电压峰值', fmt(r.peak_V), 'V'],
        ['累计伏秒峰值', fmt(Math.max(...r.voltSeconds)), 'V·s'],
      ]) + note('采用三次平滑升降流。Vloop = Lp dIp/dt + Rp Ip。'),
    ) + '<section id="voltagePlots"></section>'
  )
}

// 所有曲线用同一绘图组件，悬停显示原数值，迭代残差只在纵坐标上取对数。
function mountSolutionPlots(r) {
  if ($('convergenceChart')) {
    const series = ['磁通变化', '电流变化', 'GS 残差', '外边界']
      .slice(0, r.history[0].length)
      .map((label, i) => [label, [blue, green, orange, purple][i], r.history.map((a) => a[i])])
    mountPlots($('convergenceChart'), [
      {
        title: task === 'inverse' ? `迭代收敛 · ${r.history.length} 轮` : '迭代收敛性',
        centeredTitle: task === 'inverse',
        x: seq(r.history.length),
        series,
        xLabel: 'Iteration',
        yLabel: 'Residual',
        integerX: true,
        logY: true,
      },
    ])
  }
  if ($('voltagePlots')) {
    const x = mul(r.time_s)
    mountPlots($('ipOverview'), [
      { title: '目标电流', x, quantity: 'Ip', unit: 'kA', series: [['Ip', blue, mul(r.Ip_A, 0.001)]] },
      { title: '环电压', x, quantity: 'Vloop', unit: 'V', series: [['Vloop', orange, r.Vloop_V]] },
    ])
    mountPlots($('voltagePlots'), [
      {
        title: '累计伏秒',
        x,
        quantity: '∫ Vloop dt',
        unit: 'V·s',
        series: [['累计伏秒', green, r.voltSeconds]],
      },
      {
        title: '电流变化率',
        x,
        quantity: 'dIp/dt',
        unit: 'MA/s',
        series: [['dIp/dt', purple, mul(r.slope_A_s, 1e-6)]],
      },
    ])
  }
}

function mountProfileEditor(r) {
  if (!profileReference && r?.profiles) profileReference = r
  clearProfile = profileView(
    $('profilePanel'),
    work.plasma,
    r,
    profileReference,
    task,
    (target) => {
      if (target == null) delete q.target_betap
      else q.target_betap = target
      invalidate(true)
      $('right').style.opacity = 1
      $('right').classList.add('preview-profile')
      for (const b of $('right').querySelectorAll('[data-stage]')) b.disabled = true
    },
    () => {
      // 将这一轮设为新的位移零点。磁面和线圈电流保持不变。
      if (!last) return
      profileReference = r
      const offset = $('right').scrollTop
      render(r, last.seconds)
      $('right').scrollTop = offset
    },
  )
}
function render(r, seconds) {
  $('right').classList.remove('preview-profile')
  if (task === 'power') {
    const entry = latest.get('power')
    powerView($('center'), $('right'), r, entry.input.ip_request, entry.design, base.power)
    setStatus(
      '电源仿真 · ' +
        (r.model === 'native' ? (r.reusedNative ? '复用 C 结果' : 'Simulink C') : '耦合 RL') +
        ' · ' +
        fmt(seconds, 2) +
        ' s',
    )
    return
  }
  const title = {
    mesh: '装置截面与磁场网格',
    field: '极向磁场',
    free: '自由边界磁面',
    fixed: '固定边界磁面',
    null: '零场设计 · kA',
    inverse: '磁平衡反演',
    shot: '壁面环向电流密度',
    ip: '等离子体电流设计',
  }
  const tag =
    task === 'shot'
      ? sourceText(r) + ' · #' + q.shot
      : task === 'inverse'
        ? (q.source === 'waveform' ? '波形' : '#' + q.shot) +
          ' · ' +
          fmt(r.selected_s * 1000) +
          ' ms · ' +
          ({
            database: '数据库通道',
            magfield: 'magfield.mat',
            archive: '归档',
            mds: '原始电压',
            waveform: '自定义',
          }[r.source] || '')
        : task === 'ip'
          ? '平滑升降流'
          : task === 'null'
            ? '线圈电流 · kA'
            : task === 'mesh'
              ? r.grid.join(' × ') + ' · ' + (r.grid[0] * r.grid[1]).toLocaleString('en-US') + ' 格点'
              : r.grid.join(' × ') + ' 网格'
  $('center').innerHTML =
    `<div class="top"><h2>${title[task]}</h2><small>${
      r.maps
        ? Object.keys(r.maps)
            .map(
              (name) =>
                `<button class="component" aria-pressed="${q.component === name}" data-map="${name}">${name === 'Bp' ? '|Bp|' : name}</button>`,
            )
            .join('')
        : esc(tag)
    }</small></div>` +
    (task === 'ip'
      ? '<div id="ipOverview" class="bigplot"></div>'
      : crossSection(machine, work, task, q, r, profileReference))
  $('right').innerHTML =
    (r.overLimit?.length
      ? '<p class="error">超出装置电流限值　' + esc(r.overLimit.join('、')) + '</p>'
      : '') + output(r)
  mountSolutionPlots(r)
  if ($('profilePanel')) mountProfileEditor(r)
  if (task === 'ip' && r.stages) stageView(machine, work, q, r, $('center'), $('right'), editorActions())
  if (task === 'inverse') {
    bindLayers($('center'), task)
    if (
      r.divertorNulls?.some((p) => p.role !== 'active') ||
      (r.divertorNulls?.length && r.reference?.divertorNulls?.some((p) => p.role === 'secondary'))
    ) {
      const button = document.createElement('button')
      button.className = 'link'
      button.textContent = '偏滤器局部对照'
      button.onclick = () => showDivertorDetail(r)
      $('center').querySelector('.top').append(button)
    }
    mountPlots($('inversePlots'), inversePlots(machine, r))
  }
  if (task === 'null') {
    const key = q.component === 'Bp' ? 'bp_range_G' : 'range_G'
    $('center')
      .querySelector('.null-scale')
      .insertAdjacentHTML('beforebegin', rangeForm(q.component, r.maps[q.component]))
    const [lo, hi] = $('rangeForm').querySelectorAll('input')
    $('rangeForm').oninput = () => hi.setCustomValidity('')
    $('rangeForm').onsubmit = (e) => {
      e.preventDefault()
      if (!last) return
      const lower = Number(lo.dataset.exact),
        upper = Number(hi.dataset.exact)
      if (lower >= upper) {
        hi.setCustomValidity('色标上限应大于下限')
        hi.reportValidity()
        return
      }
      q[key] = [lower, upper]
      calculate()
    }
    $('rangeReset').onclick = () => {
      if (!last) return
      q[key] = [...base.defaults.null[key]]
      calculate()
    }
  }
  if (['fixed', 'free'].includes(task)) {
    playback($('center'), machine, work, task, q, r)
    bindLayers($('center'), task)
    if (r.converged && !draft) {
      $('right').firstElementChild.insertAdjacentHTML('beforeend', transferButtons())
      for (const button of $('right').querySelectorAll('[data-stage]'))
        button.onclick = () => {
          if (!last) return
          const key = button.dataset.stage,
            t = defaults.ip.timeline
          t[key + '_case'] = {
            plasma: clone(work.plasma),
            currents_A: clone(r.currents_A || work.currents_A),
          }
          t[key + '_scale'] = 1
          button.textContent = key === 'limiter' ? '已写入限制器参考' : '已写入偏滤器参考'
        }
    }
  }
  if (task !== 'mesh' && task !== 'shot') $('right').scrollTop = 0
  for (const btn of $('center').querySelectorAll('[data-map]'))
    btn.onclick = () => {
      if (!last) return
      q.component = btn.dataset.map
      request.params.component = q.component
      render(r, seconds)
    }
  if (task === 'fixed') updateFittedCurrents(r)
  if (task === 'mesh') {
    const inspect = (key, name) => {
      if (!$('controls').reportValidity()) return
      q[key] = name
      calculate()
    }
    for (const select of $('right').querySelectorAll('[data-inspect]')) {
      select.onchange = () => inspect(select.dataset.inspect, select.value)
    }
    $('center').querySelector('svg').onclick = (e) => {
      const node = e.target.closest('[data-probe],[data-coil]')
      if (!node) return
      if (node.dataset.probe) {
        inspect('probe', node.dataset.probe)
      } else {
        inspect('coil', node.dataset.coil)
      }
    }
  }
  if (task === 'field') {
    const pickTime = (time) => {
      if (!last || task !== 'field') return
      q.time_s = time
      if (
        r.experiment &&
        machine.coils.every((c) => work.currents_A[c.name] === r.experiment.currents_A[c.name])
      )
        q.use_measured = true
      form()
      calculate()
    }
    const plots = diagnosticPlots(machine, r, pickTime)
    mountPlots($('plots'), plots)
    if (r.experiment) {
      $('plots').insertAdjacentHTML('afterbegin', fieldSourceSummary(r, plots))
    }
  }
  if (task === 'shot') {
    q.time_s = r.selected_s
    mountPlots($('plots'), shotPlots(machine, r), r.selected_s * 1000, (time) => {
      if (!last || task !== 'shot') return
      q.time_s = time
      calculate()
    })
    $('plots').insertAdjacentHTML(
      'beforeend',
      note(
        (r.remapped ? '已按弧长将涡流分配到新单元，总电流保持不变。' : '') +
          '净电流有效段 RMSE ' +
          (r.rmse_A == null ? '无有效样本' : fmt(r.rmse_A / 1000) + ' kA') +
          '。阴影为手动排除时段。补偿后 = 实测 − 壁响应。',
      ),
    )
  }
  setStatus(
    (r.lowCurrentCheck
      ? '已计算 · 低电流磁测核对'
      : r.converged === false
        ? '未收敛'
        : r.betaFit?.matched === false
          ? '已计算 · βₚ 未达目标'
          : r.evolution?.failed
            ? '已计算 · ' + r.evolution.failed + ' 帧未收敛'
            : r.stages?.some((s) => s.matched === false)
              ? '已计算 · 位形待核对'
              : '已计算') +
      ' · ' +
      fmt(seconds, 2) +
      ' s',
    r.converged === false ||
      r.betaFit?.matched === false ||
      r.evolution?.failed > 0 ||
      r.stages?.some((s) => s.matched === false),
  )
}
function ipInput() {
  const params = { ...defaults.ip, null: defaults.null }
  if (params.wall_drive === 'off') params.eddy_trim = false
  delete params.evolution
  return { task: 'ip', machine, case: cases.ip, params, mesh: defaults.mesh }
}

// 保留原时轴和最终总电流。Ip 输入没有改变时，调限压值、换模型均复用同一份设计。
async function simulatePower(entry, show) {
  const ip = entry.input.ip_request
  if (!ip.params.staged) throw Error('请先在 Ip 波形中启用关键时刻设计')
  const key = inputKey(ip)
  let pulse = latest.get('ip')
  if (pulse?.key !== key || pulse.controller?.signal.aborted) {
    pulse = { key, input: ip, ready: false, job: runDesign(ip, () => {}) }
    latest.set('ip', pulse)
  }
  try {
    const result = await pulse.job
    if (result.error) throw Error(result.error)
    pulse.ready = true
    entry.design = result.result
  } catch (error) {
    if (latest.get('ip') === pulse) latest.delete('ip')
    throw error
  }
  show({
    kind: 'power',
    message: entry.input.params.model === 'native' ? '正在运行 Simulink C 模型…' : '正在计算 11 路电源响应…',
  })
  const dynamic = entry.input.params.loop !== 'fixed'
  const waveform = powerWaveform(entry.design, dynamic ? 'loop' : false)
  return runDesign({ ...entry.input, waveform }, show, entry.controller?.signal)
}
function payload() {
  if (task === 'power') return { task, params: q, ip_request: ipInput() }
  const params = { ...q }
  if (task === 'ip' && q.staged) {
    params.null = defaults.null
    if (q.wall_drive === 'off') params.eddy_trim = false
  }
  if (
    ((task === 'field' && q.sources?.includes('raw')) ||
      task === 'shot' ||
      (task === 'inverse' && q.source !== 'database')) &&
    q.source !== 'waveform'
  ) {
    // 导入的完整请求保留其自身标定版本，表格编辑只给当前浏览器的取数请求用。
    const changes = parameters.overrides()
    if (!q.calibration && changes) params.calibration = changes
  }
  return { task, machine, case: work, params, mesh: defaults.mesh }
}
let parameters
// 每个面板仅保留最近一套输入和结果。切换分量、隐藏图层不改变物理计算。
// 在其他面板修改装置、剖分、阶段参数后，旧结果不会命中。
const latest = new Map()
function inputKey(input) {
  if (input.task === 'power') return JSON.stringify([input.params, inputKey(input.ip_request)])
  const { factor, probe_n, segment_m, nx, nz } = input.mesh
  const params = { ...input.params }
  delete params.component
  delete params.show
  if (input.task === 'ip' && params.timeline) {
    params.timeline = { ...params.timeline }
    delete params.timeline.traceCoil
  }
  if (params.null) {
    params.null = { ...params.null }
    delete params.null.component
  }
  return JSON.stringify({ ...input, params, mesh: { factor, probe_n, segment_m, nx, nz } })
}
// 只用服务器回传的通道进度，不用定时器模拟下载。
function showDownload(frame) {
  if (!$('fetchProgress')) {
    $('right').style.opacity = 1
    $('right').innerHTML =
      '<div id="fetchProgress" role="status"><h3>载入实验数据</h3><progress></progress><p></p><small></small></div>'
  }
  const block = $('fetchProgress'),
    bar = block.querySelector('progress')
  if (frame.total) {
    bar.max = frame.total
    bar.value = frame.done
  } else bar.removeAttribute('value')
  block.querySelector('p').textContent = frame.message
  block.querySelector('small').textContent = frame.channel ? '已完成 ' + frame.channel : ''
  setStatus(
    frame.total && frame.channel ? '取数中 · ' + frame.done + ' / ' + frame.total : frame.message,
    true,
  )
}
async function calculate(onSwitch = false, evolve = false) {
  updateDraft()
  const keepScroll = $('right').classList.contains('preview-profile') ? $('right').scrollTop : 0
  $('right').classList.remove('preview-profile')
  const id = ++runID
  const input = clone(payload())
  // 逐帧重算只由演化按钮或导入请求触发；切换面板可复用这次演化结果。
  if (task === 'ip') delete input.params.evolution
  const key = inputKey(input)
  if (evolve) input.params.evolution = true
  let entry = latest.get(task)
  const reuse = onSwitch === true && entry?.key === key
  const cached = reuse && entry.ready
  if (task === 'power') {
    $('center').inert = $('right').inert = true
    if (!reuse && entry?.controller) entry.controller.abort()
    const longRun = q.model === 'native' || q.loop !== 'fixed'
    if (!reuse && onSwitch === true && longRun) {
      $('center').innerHTML =
        '<div class="power-wait">设计输入已更新。点击“运行电源仿真”开始计算。</div>'
      invalidate()
      return
    }
    if (!cached) {
      $('center').innerHTML =
        '<div class="power-wait"><span role="status" id="powerWait">正在读取 Ip 设计波形…</span><progress id="powerBar" max="1" aria-label="电源仿真进度"></progress>' +
        (longRun ? '<button id="stopPower">停止仿真</button>' : '') +
        '</div>'
      $('center').inert = false
      $('right').replaceChildren()
    }
  }
  if (task === 'ip' && !reuse) entry?.controller?.abort()
  const start = performance.now()
  setStatus(
    cached
      ? '载入上次结果…'
      : task === 'ip' && q.staged
        ? '计算零场与节点平衡…'
        : q.source === 'mds'
          ? '正在读取 MDSplus'
          : '计算中…',
    true,
  )
  last = null
  $('download').disabled = true
  if (task === 'fixed') updateFittedCurrents()
  $('run').disabled = true
  $('center').style.opacity = 0.55
  $('right').style.opacity = 0.55
  try {
    if (
      !cached &&
      ((task === 'field' && q.compare) || (['shot', 'inverse'].includes(task) && q.source !== 'waveform'))
    )
      showDownload({ message: '正在准备 #' + q.shot + ' 的实验数据…' })
    if (!reuse) {
      entry = { key, ready: false, input }
      if (task === 'ip' && input.params.evolution) entry.controller = new AbortController()
      latest.set(task, entry)
      // 在结果返回前离开再回来时，继续等待同一个请求，不重复排队。
      if (task === 'power') {
        entry.id = id
        if (q.model === 'native' || q.loop !== 'fixed') entry.controller = new AbortController()
        entry.job = simulatePower(entry, (frame) => {
          entry.message = frame.message
          if (entry.id === runID && $('powerWait')) {
            $('powerWait').textContent = frame.message
            if (frame.fraction != null) $('powerBar').value = frame.fraction
            setStatus(frame.message, true)
          }
        })
      } else
        entry.job = runDesign(
          input,
          (frame) => {
            if (entry.id !== runID) return
            if (frame.kind === 'download') return showDownload(frame)
            if (frame.kind === 'evolution') {
              setStatus(frame.message, true)
              if (frame.snapshot) {
                $('center').style.opacity = 1
                showPulseFrame($('center'), machine, work, frame.bounds, frame.snapshot)
              }
              return
            }
            if (frame.kind === 'beta') return setStatus(frame.message, true)
            $('center').style.opacity = 1
            setStatus('迭代中 · ' + frame.step + ' 轮')
            showFrame($('center'), machine, work, task, q, frame, work.bounds)
          },
          entry.controller?.signal,
        )
    }
    entry.id = id
    if (task === 'power' && $('stopPower')) $('stopPower').onclick = () => entry.controller.abort()
    if (task === 'power' && entry.message && $('powerWait')) $('powerWait').textContent = entry.message
    if (task === 'ip') {
      $('right').inert = true
      pulseControls(cached ? null : entry)
    }
    if (onSwitch && !cached && ['free', 'ip', 'inverse', 'fixed'].includes(task)) {
      $('center').innerHTML =
        '<div class="top"><h2>装置截面</h2><small>正在求解，稍后显示磁面</small></div>' +
        crossSection(machine, work, 'preview', {}, { currents_A: {} })
      if (!$('fetchProgress'))
        $('right').innerHTML = '<div><h3>正在计算</h3><p>可以先查看其他面板，返回时会显示计算结果。</p></div>'
    }
    const data = await entry.job
    if (data.error) throw Error(data.error)
    entry.ready = true
    if (id !== runID) return
    if (task === 'field') delete q.refresh
    if (task === 'field' && q.use_measured) {
      work.currents_A = clone(data.result.currents_A)
      delete q.use_measured
      form()
    }
    if (task === 'fixed' && q.controls)
      q.controls = data.result.controls.map(({ r, z, kind, weight }) => ({ r, z, kind, weight }))
    // βₚ 仅作为这一次调节的目标。回算和写入时序都传递实际收敛的剖面参数。
    if (data.result.betaFit) {
      work.plasma.profile.fp_ratio = data.result.betaFit.weight
      delete q.target_betap
    }
    render(data.result, data.seconds)
    if (
      task === 'inverse' &&
      location.search &&
      (q.source === 'database' || location.search.includes('startup='))
    ) {
      const address = new URL(location.href)
      if (address.searchParams.has('shot')) {
        address.searchParams.set('shot', q.shot)
        address.searchParams.set('ms', fmt(q.time_s * 1000, 6))
        if (q.startup_fit && q.source === 'mds') address.searchParams.set('startup', '1')
        else address.searchParams.delete('startup')
        history.replaceState(null, '', address)
      }
    }
    if (keepScroll) $('right').scrollTop = keepScroll
    last = data
    updateDraft(data.result)
    request = task === 'ip' ? entry.input : input
    // 求解时可能吸附打击点或把时间对齐到采样点，按校正后的界面参数判定下次是否复用。
    entry.key = inputKey(payload())
    if (cached)
      $('status').textContent =
        $('status').textContent.split(' · ').slice(0, -1).join(' · ') +
        ' · 复用结果 ' +
        Math.round(performance.now() - start) +
        ' ms'
    $('download').disabled = false
  } catch (e) {
    if (latest.get(input.task) === entry) latest.delete(input.task)
    if (id !== runID) return
    if (task === 'fixed') updateFittedCurrents()
    if (task === 'ip' && e.name === 'AbortError') {
      setStatus('已停止演化，正在恢复节点预览')
      return calculate()
    }
    if (task === 'power' && e.name === 'AbortError') {
      $('center').innerHTML = '<div class="power-wait">已停止电源仿真，可修改参数后重新运行。</div>'
      setStatus('已停止仿真', true)
      return
    }
    if (task === 'field') {
      delete q.use_measured
      delete q.refresh
    }
    $('center').innerHTML = '<div class="error">计算未完成。' + esc(e.message) + '</div>'
    $('right').innerHTML = ''
    if (task === 'ip' && q.staged) {
      $('right').innerHTML =
        '<section class="pulse-tools">' +
        (evolve ? '<button id="retryPreview">返回节点预览</button>' : '') +
        (stageUndo ? '<button id="undoStage">撤销上次关键时刻修改</button>' : '') +
        (q.timeline.keyframes ? '<button id="restoreStages">恢复默认阶段</button>' : '') +
        '</section>'
      if ($('retryPreview')) $('retryPreview').onclick = () => calculate()
      if ($('undoStage')) $('undoStage').onclick = undoStages
      if ($('restoreStages')) $('restoreStages').onclick = () => changeStages(null, null)
    }
    if (task === 'free' || task === 'fixed') {
      $('right').innerHTML = '<section id="profilePanel"></section>'
      mountProfileEditor(null)
    }
    setStatus('检查输入', true)
  } finally {
    if (id === runID) {
      if (task === 'power') $('center').inert = $('right').inert = false
      if (task === 'ip') {
        $('right').inert = false
        pulseControls()
      }
      $('center').style.opacity = 1
      $('right').style.opacity = 1
      $('run').disabled = false
    }
  }
}
function select(name, execute = true) {
  clearProfile = null
  profileReference = null
  if (draft && name !== draft.task) draft = null
  task = name
  $('center').inert = false
  $('right').inert = false
  parameters.show(task === 'mesh' ? 'geometry' : null)
  history.replaceState(null, '', '#' + task)
  q = draft ? draft.params : defaults[name]
  if (task === 'ip' || task === 'power') {
    initTimeline(defaults.ip, base.defaults.ip)
    nullOptions(machine, defaults.null, base.defaults.null)
  }
  if (task === 'mesh') {
    q.show = { grid: true, MPT: true, MPN: true, FLUX: true, ...q.show }
    q.nx ??= base.defaults.mesh.nx
    q.nz ??= base.defaults.mesh.nz
    if (!machine.probes.some((v) => v.name === q.probe)) q.probe = machine.probes[0].name
    if (!machine.coils.some((v) => v.name === q.coil)) q.coil = machine.coils[0].name
  }
  work = draft ? draft.work : cases[name]
  showDraft()
  for (const button of document.querySelectorAll('nav button'))
    button.setAttribute('aria-selected', button.dataset.task === task)
  $('run').textContent =
    task === 'power'
      ? '运行电源仿真'
      : task === 'ip' && q.staged
        ? '计算节点与波形'
        : task === 'inverse'
          ? '反演所选时刻'
          : task === 'shot'
            ? '计算涡流'
            : '运行计算'
  form()
  $('controls').scrollTop = 0
  $('right').scrollTop = 0
  document.querySelector('main').dataset.module = task
  $('center').innerHTML = ''
  $('right').innerHTML = ''
  if (execute) calculate(true)
  else invalidate()
}
const nav = document.querySelector('nav')
nav.innerHTML = Object.entries(modules)
  .map(
    ([name, [title, d]]) =>
      `<button data-task="${name}"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg>${title}</button>`,
  )
  .join('')
nav.onclick = (e) => {
  const target = e.target.closest('button')
  if (target) select(target.dataset.task)
}
$('controls').onsubmit = (e) => {
  e.preventDefault()
  calculate()
}
$('reset').onclick = () => {
  if (draft) {
    draft = makeDraft(draft.items, draft.node, draft.stages, defaults, base, cases.ip)
    select(task)
    return
  }
  if (task === 'ip') activeStage = stageUndo = null
  defaults[task] = clone(base.defaults[task])
  cases[task] = clone(base.case)
  select(task)
}
function download(name, obj) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(obj, null, 2)], { type: 'application/json' }))
  const a = document.createElement('a')
  a.href = url
  a.download = name + '.json'
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
$('download').onclick = () => {
  if (last) download('GS-Lab-' + last.task, { request, ...last })
}
function edit() {
  const options = { machine, case: work, params: q, request: payload() }
  $('editor').value = JSON.stringify(options[$('kind').value], null, 2)
  $('message').textContent = '修改仅影响当前页面。导出完整请求可由 CLI 或 HTTP 接口复算。'
}
$('settings').onclick = () => {
  edit()
  $('dialog').showModal()
}
$('close').onclick = () => $('dialog').close()
$('kind').onchange = edit
$('import').onclick = () => $('file').click()
$('file').onchange = async (e) => {
  if (e.target.files.length) $('editor').value = await e.target.files[0].text()
  e.target.value = ''
}
$('save').onclick = () => {
  try {
    download($('kind').value, JSON.parse($('editor').value))
  } catch (e) {
    $('message').textContent = e.message
  }
}
$('restore').onclick = () => {
  ;({ machine, case: work, defaults } = clone(base))
  cases = isolatedCases()
  activeStage = stageUndo = null
  $('dialog').close()
  select(task)
}
$('apply').onclick = () => {
  const old = clone({ machine, work, defaults, task, cases })
  try {
    const obj = JSON.parse($('editor').value)
    const kind = $('kind').value
    if (kind === 'machine') machine = obj
    if (kind === 'case') work = obj
    if (kind === 'params') defaults[task] = { ...clone(base.defaults[task]), ...obj }
    if (kind === 'request') {
      const input = obj.request || obj
      if (!Object.hasOwn(modules, input.task)) throw Error('未知任务')
      task = input.task
      if (input.machine) machine = input.machine
      if (input.mesh) defaults.mesh = { ...clone(base.defaults.mesh), ...input.mesh }
      work = input.case || cases[task]
      defaults[task] = { ...clone(base.defaults[task]), ...input.params }
      if (task === 'power' && input.ip_request) {
        const ip = input.ip_request
        if (ip.machine) machine = ip.machine
        if (ip.mesh) defaults.mesh = { ...clone(base.defaults.mesh), ...ip.mesh }
        if (ip.case) cases.ip = ip.case
        defaults.ip = { ...clone(base.defaults.ip), ...ip.params }
        if (ip.params?.null) defaults.null = clone(ip.params.null)
        delete defaults.ip.null
        activeStage = stageUndo = null
      }
      if (task === 'ip') {
        if (input.params?.null) defaults.null = clone(input.params.null)
        defaults.ip.staged = input.params?.staged ?? false
      }
      if (task === 'shot' && defaults.shot.source === 'waveform') {
        const t = defaults.shot.waveform.time_s
        defaults.shot.start_s = input.params.start_s ?? t[0]
        defaults.shot.end_s = input.params.end_s ?? t.at(-1)
        if (!input.params.sample_Hz) defaults.shot.sample_Hz = null
      }
    }
    if (
      !Array.isArray(machine.coils) ||
      !Array.isArray(machine.probes) ||
      !machine.vessel ||
      !machine.divertor ||
      !work.currents_A ||
      !work.plasma
    )
      throw Error('请检查所选 JSON 类型')
    // 兼容旧导出文件。只有限制器逐点相同，才可沿用当前装置的绘图断点。
    if (
      !machine.limiter_gap_after &&
      JSON.stringify(machine.limiter) === JSON.stringify(base.machine.limiter)
    )
      machine.limiter_gap_after = base.machine.limiter_gap_after
    cases[task] = work
    if (task === 'ip') activeStage = stageUndo = null
    select(task, false)
    $('dialog').close()
    const evolve = task === 'ip' && q.staged && q.evolution
    if (task === 'ip') delete q.evolution
    calculate(false, evolve)
  } catch (e) {
    ;({ machine, work, defaults, task, cases } = old)
    work = cases[task]
    q = defaults[task]
    form()
    if (task === 'fixed' && last?.task === task) updateFittedCurrents(last.result)
    $('message').textContent = e.message
  }
}
