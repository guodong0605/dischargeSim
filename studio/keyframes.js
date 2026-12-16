// Ip 关键时刻编辑。时间统一为 s，电流统一为 A。界面只在输入和显示时换算单位。
// 例：选中偏滤器，插入 550 ms 的 XPT，进入固定边界。确认后才替换时序中的这一点。
import { esc, fmt } from './plot.js'

const ms = (t) => fmt(t * 1000, 9)
const originalIds = ['pre', 'start', 'limiter', 'divertor', 'flat', 'end']
const anchors = ['pre', 'start', 'end']
const sourceName = { base: '时序参考', fixed: '固定边界', null: '零场设计', interpolate: '相邻点插值' }

// 只带走设计输入。已收敛的磁面、补偿后的电流和涡流均为计算结果，不能再当作原始输入。
export function definitions(timeline, stages) {
  return stages.map((s, i) => {
    const id = s.id ?? originalIds[i]
    const saved = timeline.keyframes?.find((item) => item.id === id)
    return { source: 'base', ...structuredClone(saved), id, label: s.label, time_s: s.time_s, Ip_A: s.Ip_A }
  })
}

export function replaceNode(items, node) {
  return [...items.filter((v) => v.id !== node.id), node].sort((a, b) => a.time_s - b.time_s)
}

// 插入时以当前波形作为默认值。允许非整数毫秒，不能把选取时刻取整到下一行。
function valueAt(r, t) {
  const i = r.time_s.findIndex((v) => v >= t)
  if (i <= 0) return 0
  const f = (t - r.time_s[i - 1]) / (r.time_s[i] - r.time_s[i - 1])
  return r.Ip_A[i - 1] * (1 - f) + r.Ip_A[i] * f
}

function openNodeDialog(q, r, items, selected, time, submit) {
  const isNew = !selected
  const id = selected?.id ?? 'kf-' + crypto.randomUUID()
  const anchor = anchors.includes(id)
  const canRestore = originalIds.includes(id)
  const dlg = document.createElement('dialog')
  dlg.className = 'keyframe-dialog'
  dlg.setAttribute('aria-labelledby', 'kfHeading')
  dlg.innerHTML = `<form>
    <div class="top"><h2 id="kfHeading">${isNew ? '插入关键时刻' : '编辑关键时刻'}</h2>
    <button type="button" class="link" data-cancel>取消</button></div>
    <div class="kf-body">
      <label>阶段名称<input id="kfLabel" required maxlength="32" list="kfExamples" placeholder="例如 XPT" autocomplete="off"></label>
      <datalist id="kfExamples"><option value="XPT"><option value="限制器"><option value="单零偏滤器"><option value="双零偏滤器"><option value="零场"></datalist>
      <div class="kf-values"><label>时刻 · ms<input type="number" id="kfTime" required step="any"></label>
      <label>等离子体电流 · kA<input type="number" id="kfIp" required step="any"></label></div>
      <label>设计方式<select id="kfMode"></select></label>
      <p data-help></p>
      <p data-error role="alert" hidden></p>
    </div>
    <div class="actions"><small data-span></small><button type="submit" class="primary"></button></div>
  </form>`
  document.body.append(dlg)
  const el = (selector) => dlg.querySelector(selector)
  const label = el('#kfLabel'),
    when = el('#kfTime'),
    ip = el('#kfIp'),
    mode = el('#kfMode')
  const help = el('[data-help]'),
    error = el('[data-error]'),
    go = el('button[type="submit"]')
  const lo = items[0].time_s,
    hi = items.at(-1).time_s
  const defaultIp = selected?.Ip_A ?? valueAt(r, time)
  label.value = selected?.label ?? (defaultIp ? '新位形' : '零场')
  when.value = ms(time)
  ip.value = fmt(defaultIp / 1000, 9)
  const add = (text, value) => mode.add(new Option(text, value))
  if (selected && selected.source !== 'base') add('保留当前设置 · ' + sourceName[selected.source], 'keep')
  if (canRestore) add(selected.source === 'base' ? '沿用左侧时序参数' : '恢复原始阶段参考', 'base')
  if (!anchor || (id === 'start' && defaultIp !== 0)) add('编辑固定边界', 'fixed')
  if (!anchor || id === 'pre' || (id === 'start' && defaultIp === 0)) add('编辑零场', 'null')
  if (!anchor) add('相邻点插值', 'interpolate')
  const previous = items.filter((item) => item.time_s < time).at(-1)
  if (!anchor && previous?.source === 'fixed') add('沿用前一平衡 · ' + previous.label, 'copy')
  if (isNew) mode.value = defaultIp ? 'fixed' : 'null'

  // 改名、移动已确定的节点时保留原解。改变固定边界的 Ip 则必须重新求解。
  function update() {
    const action = mode.value
    const base = action === 'base'
    when.disabled = anchor || base || action === 'copy'
    ip.disabled =
      anchor ||
      base ||
      action === 'copy' ||
      action === 'null' ||
      (action === 'keep' && selected.source !== 'interpolate')
    if (when.disabled) when.value = ms(time)
    if (action === 'copy') ip.value = fmt(previous.Ip_A / 1000, 9)
    else if (action === 'null') ip.value = '0'
    else if (ip.disabled) ip.value = fmt(defaultIp / 1000, 9)
    else if (action === 'fixed' && !Number(ip.value))
      ip.value = fmt((valueAt(r, Number(when.value) / 1000) || q.target_A) / 1000, 9)
    help.textContent = {
      keep: '保留当前设计。若要调整固定边界的电流，请切换到“编辑固定边界”重新求解。',
      copy: '复制前一时刻的 Ip、目标边界及参考电流，使这段时间维持同一设计。两点日后可分别修改。',
      base:
        selected?.source === 'base'
          ? '时间和电流由左侧时序参数决定。选择独立设计后可另设中间时刻。'
          : '恢复左侧时序设定，同时移除本阶段单独保存的平衡。',
      fixed: '从已有位形开始编辑 LCFS、X 点和打击点。确认后采用拟合的线圈总电流，相邻区间重新插值。',
      null:
        id === 'pre'
          ? '修改整段预充的零场基准。按预充方式升流时，起点电流仍为零。'
          : 'Ip 设为 0。确认后使用本时刻的零场线圈电流。',
      interpolate: '设定本时刻的 Ip，线圈电流由相邻参考插值。之后仍可为它单独设计位形。',
    }[action]
    const t = Number(when.value) / 1000
    const others = items.filter((s) => s.id !== id)
    const left = others.filter((s) => s.time_s < t).at(-1)
    const right = others.find((s) => s.time_s > t)
    el('[data-span]').textContent =
      left && right ? ms(left.time_s) + ' – ' + ms(right.time_s) + ' ms' : ms(lo) + ' – ' + ms(hi) + ' ms'
    go.textContent =
      action === 'fixed'
        ? '进入固定边界 →'
        : action === 'null'
          ? '进入零场设计 →'
          : isNew
            ? '插入并计算'
            : '保存并计算'
    error.hidden = true
  }
  let manualIp = false
  ip.oninput = () => {
    manualIp = true
    error.hidden = true
  }
  when.oninput = () => {
    if (isNew && !manualIp && !ip.disabled) ip.value = fmt(valueAt(r, Number(when.value) / 1000) / 1000, 9)
    update()
  }
  mode.onchange = update
  el('[data-cancel]').onclick = () => dlg.close()
  dlg.onclose = () => dlg.remove()
  el('form').onsubmit = (event) => {
    event.preventDefault()
    const name = label.value.trim(),
      t = Number((Number(when.value) / 1000).toFixed(12)),
      amps = Number(ip.value) * 1000
    const action = mode.value
    function fail(text) {
      error.hidden = false
      error.textContent = text
    }
    if (!name) return fail('请填写阶段名称。')
    if (!anchor && !(lo < t && t < hi)) return fail('时刻应在预充起点和降流结束之间。')
    if (items.some((s) => s.id !== id && Math.abs(s.time_s - t) < 1e-12))
      return fail('此时刻已有一个阶段，请修改时间或直接编辑已有阶段。')
    if (action === 'fixed' && !amps) return fail('固定边界需要非零 Ip。无等离子体时请选择零场。')
    if (amps * q.target_A < 0) return fail('请保持与目标 Ip 一致的电流方向。')
    if (amps && t <= (q.timeline.startup === 'ecrh' ? -0.2 : 0)) return fail('开始建流前 Ip 应为 0。')
    if (action === 'copy') {
      dlg.close()
      return submit({ ...structuredClone(previous), id, label: name, time_s: t }, action)
    }
    const node = {
      ...(action === 'keep' || selected?.source === action ? selected : {}),
      id,
      label: name,
      time_s: t,
      Ip_A: amps,
      source: action === 'keep' ? selected.source : action,
    }
    dlg.close()
    submit(node, action)
  }
  update()
  dlg.showModal()
  label.select()
}

export const toolbar = `<section class="kf-actions" aria-label="关键时刻操作">
  <button id="insertStage" class="primary"><span aria-hidden="true">＋</span> 插入时刻</button>
  <button id="editBalance"></button><button id="editStage">时刻设置</button>
  <button id="deleteStage">删除</button>
  <button id="undoStage" class="link" hidden>撤销</button>
  <small id="stageSource"></small>
</section>`

// 只把选中节点与时刻交回页面。表格编辑、取消与回放始终使用同一次预览的输入快照。
export function bindKeyframes(host, q, r, actions, stop) {
  const items = definitions(q.timeline, r.stages)
  const el = (selector) => host.querySelector(selector)
  let chosen, time
  function submit(node, action) {
    if (action === 'fixed' || action === 'null') actions.edit(items, node, r.stages)
    else actions.commit(replaceNode(items, node), node.id)
  }
  el('#insertStage').onclick = () => {
    stop()
    const start = items.findIndex((v) => v === chosen)
    const left = Math.min(start, items.length - 2)
    const t = chosen ? (items[left].time_s + items[left + 1].time_s) / 2 : time
    openNodeDialog(q, r, items, null, t, submit)
  }
  el('#editStage').onclick = () => {
    stop()
    openNodeDialog(q, r, items, chosen, time, submit)
  }
  el('#editBalance').onclick = () => {
    stop()
    const source = chosen.Ip_A ? 'fixed' : 'null'
    submit({ ...chosen, source }, source)
  }
  el('#deleteStage').onclick = () => {
    stop()
    const i = items.indexOf(chosen)
    actions.commit(
      items.filter((s) => s !== chosen),
      items[i - 1].id,
    )
  }
  el('#undoStage').hidden = !actions.undo
  el('#undoStage').onclick = () => {
    stop()
    actions.undo()
  }
  return (stage, t) => {
    time = t
    chosen = stage ? items[r.stages.indexOf(stage)] : null
    for (const key of ['#editBalance', '#editStage', '#deleteStage']) el(key).hidden = !chosen
    if (!chosen) {
      el('#stageSource').textContent = '在 ' + ms(t) + ' ms 插入关键时刻'
      return
    }
    actions.selected(chosen.id)
    el('#editBalance').textContent = chosen.Ip_A ? '编辑固定边界' : '编辑零场'
    el('#editBalance').hidden = chosen.id === 'end'
    el('#deleteStage').hidden = anchors.includes(chosen.id)
    el('#stageSource').textContent = sourceName[chosen.source]
    el('#insertStage').title = chosen.id === 'end' ? '在本阶段之前插入' : '在本阶段之后插入'
  }
}

// 在固定边界或零场面板中编辑独立副本。优先用上次保存的拟合输入，
// 初次编辑取本时刻或之前最近的参考平衡。不开启跨节点共享的控制点数组。
export function makeDraft(items, node, stages, defaults, base, ipCase) {
  const start = { items, node, stages, task: node.source, work: structuredClone(ipCase) }
  if (node.source === 'null') {
    const pre = items.find((v) => v.id === 'pre')
    start.params = structuredClone({
      ...base.defaults.null,
      ...defaults.null,
      ...(node.null_params || pre?.null_params),
    })
    return start
  }
  const supported = stages.filter((s) => s.plasma && s.Ip_A)
  const match = supported.find((s) => s.id === node.id)
  const ref = match || supported.filter((s) => s.time_s <= node.time_s).at(-1) || supported[0]
  const parent = items.find((v) => v.id === ref?.id)
  const saved = node.case ? node : parent?.source === 'fixed' ? parent : null
  const c = start.work
  start.params = structuredClone({ ...base.defaults.fixed, ...saved?.fixed_params })
  c.plasma = structuredClone(saved?.case.plasma || ref?.plasma || c.plasma)
  c.plasma.Ip_A = node.Ip_A
  c.currents_A = structuredClone(
    saved?.reference_A || saved?.case.currents_A || ref?.currents_A || c.currents_A,
  )
  const curve = saved?.case.boundary || ref?.boundary || c.boundary
  const closed = curve[0].every((v, i) => v === curve.at(-1)[i])
  c.boundary = structuredClone(closed ? curve.slice(0, -1) : curve)
  return start
}

// 记录求解输入、控制点及拟合输出，便于导出后重新打开同一个节点。
// 拟合得到的是线圈总电流。零场或涡流补偿不在此处重复加入。
export function solvedNode(draft, work, params, r) {
  const { id, label, time_s, Ip_A, source } = draft.node
  const snapshot = { id, label, time_s, Ip_A, source }
  if (source === 'null') snapshot.null_params = structuredClone(params)
  else {
    snapshot.fixed_params = structuredClone(params)
    snapshot.reference_A = structuredClone(work.currents_A)
    snapshot.case = {
      plasma: structuredClone(work.plasma),
      currents_A: structuredClone(r.currents_A),
      boundary: structuredClone(r.boundary.slice(0, -1)),
    }
    snapshot.fitType = r.fitType
  }
  return snapshot
}
