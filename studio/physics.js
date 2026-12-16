// 控件只负责装置选择、网格与进度。矩阵、磁链和绝对剖面均由服务端计算。
// 例 greenControls(setup.greenGroups, mesh) 返回可直接放在电磁响应表单内的区域。
import { esc, fmt } from './plot.js'
import { runDesign } from './designer.js'

const byId = (id) => document.getElementById(id)
const folded = new Set()
export function foldGroup(title, body, open = true, id = title) {
  return `<details class="setting-group" data-fold="${esc(id)}" ${open ? 'open' : ''}><summary>${esc(title)}</summary><div>${body}</div></details>`
}
// 重建表单或切换面板时保留折叠状态。通过键盘打开隐藏的无效输入框也能看到错误。
export function bindFolds(host, task) {
  for (const item of host.querySelectorAll('details[data-fold]')) {
    const key = task + '/' + item.dataset.fold
    const initial = item.open
    if (folded.has(key)) item.open = !initial
    item.ontoggle = () => {
      if (item.open === initial) folded.delete(key)
      else folded.add(key)
    }
  }
  host.addEventListener('invalid', revealInvalid, true)
}
function revealInvalid(e) {
  const details = e.target.closest('details[data-fold]')
  if (details) details.open = true
}

const batch = { selected: null, running: false, signature: '', message: '', frame: null, result: null }
export function greenControls(labels, mesh) {
  batch.selected ??= Object.keys(labels)
  const choices = Object.entries(labels)
    .map(
      ([key, title]) =>
        `<label><input type="checkbox" data-green="${key}" ${batch.selected.includes(key) ? 'checked' : ''}>${esc(title)}</label>`,
    )
    .join('')
  return foldGroup(
    '计算格林函数 · HDF5',
    `
    <p>${mesh.nx} × ${mesh.nz} 格点 · 探针 ${mesh.probe_n} × ${mesh.probe_n}<br>线圈 ${mesh.factor} 倍 · 涡流单元长度 ≤ ${fmt(1000 * mesh.segment_m)} mm</p>
    <div class="green-selection"><span>电流源 → 接收端</span><button type="button" class="link" id="allGreens"></button></div>
    <div id="greenList">${choices}</div>
    <button id="generateGreens" type="button">计算并保存 .h5</button>
    <p>所选矩阵合并到 data/greens/ 下的一个新文件，保留之前的计算。</p>
    <div id="greenStatus" role="status"></div>`,
    false,
    'greens',
  )
}
function progressText(frame) {
  if (!frame) return ''
  const scale = frame.total ? `max="${frame.total}" value="${frame.done}"` : ''
  return `<progress ${scale}></progress><p>${esc(frame.message)}</p>`
}
export function bindGreens(machine, mesh, setup, finished) {
  const checks = [...byId('greenList').querySelectorAll('[data-green]')]
  const toggle = byId('allGreens'),
    go = byId('generateGreens')
  const { nx, nz, probe_n, factor, segment_m } = mesh
  const grid = { nx, nz, probe_n, factor, segment_m }
  const signature = JSON.stringify([machine, grid])
  if (!batch.result && setup.latestGreen) {
    batch.result = setup.latestGreen
    const { nx, nz, probe_n, factor, segment_m } = batch.result.mesh
    batch.signature = JSON.stringify([setup.machine, { nx, nz, probe_n, factor, segment_m }])
  }
  function render() {
    for (const check of checks) check.disabled = batch.running
    toggle.disabled = batch.running
    toggle.textContent = batch.selected.length === checks.length ? '全不选' : '全选'
    go.disabled = batch.running || !batch.selected.length
    go.textContent = batch.running ? '正在生成…' : `计算 ${batch.selected.length} 组并保存 .h5`
    const status = byId('greenStatus')
    if (!status) return
    if (batch.running) status.innerHTML = progressText(batch.frame)
    else if (batch.message) status.innerHTML = `<p class="warn">${esc(batch.message)}</p>`
    else if (batch.result) {
      const r = batch.result
      status.innerHTML = `<p class="${batch.signature === signature ? 'good' : 'warn'}">${batch.signature === signature ? '已保存' : '上次文件的几何或剖分已变更'} · ${fmt(r.bytes / 1e6, 2)} MB</p>
      <code>${esc(r.path)}</code>
      <table><tbody>${r.matrices.map((m) => `<tr><td>${esc(m.label)}</td><td>${m.shape.join(' × ')}</td></tr>`).join('')}</tbody></table>`
    }
  }
  function sync() {
    batch.selected = checks.filter((c) => c.checked).map((c) => c.dataset.green)
    render()
  }
  toggle.onclick = () => {
    const value = batch.selected.length !== checks.length
    for (const check of checks) check.checked = value
    sync()
  }
  for (const check of checks) check.onchange = sync
  batch.paint = render
  go.onclick = async () => {
    batch.running = true
    batch.frame = { message: '准备单位电流与接收点…' }
    batch.message = ''
    render()
    try {
      const response = await runDesign(
        { task: 'greens', machine, mesh: grid, params: { selected: batch.selected } },
        (frame) => {
          batch.frame = frame
          batch.paint()
        },
      )
      if (response.error) throw Error(response.error)
      batch.result = response.result
      batch.signature = signature
      finished()
    } catch (e) {
      batch.message = '保存失败 · ' + e.message
    } finally {
      batch.running = false
      batch.paint()
    }
  }
  render()
}

// 只有拟合时扣壁并且存在独立时序时才允许加入等离子体驱动，切换数据源时立即重查。
const fluxJob = { shot: null, frame: null, error: '' }
export function bindWallOptions(task, q, setup, bindings, machine, onChange) {
  const input = (key) =>
    document.querySelector(
      '#controls [data-i="' + bindings.findIndex((b) => b.obj === q && b.key === key) + '"]',
    )
  const drive = input('plasma_drive'),
    note = byId('wallHint'),
    prepare = byId('prepareFlux')
  const update = () => {
    const shot = String(q.shot)
    const allowed = task === 'inverse' && ['database', 'magfield', 'mds'].includes(q.source)
    const stored = allowed && setup.preparedFlux[shot]
    const builtIn = q.source === 'archive' && Number(q.shot) === 23689
    const supplied = q.source === 'waveform' && q.waveform?.phi?.length
    const off = task === 'inverse' && !q.compensate
    if (task === 'inverse') {
      const fit = input('startup_fit')
      fit.disabled = off
      if (off) q.startup_fit = fit.checked = false
      input('startup_prior_kA').disabled = !q.startup_fit
      input('startup_background').disabled = !q.startup_fit
    }
    const ms = q.time_s * 1000
    const covered = stored && ms >= stored.start_ms && ms <= stored.end_ms
    drive.disabled = off || !(builtIn || supplied || covered)
    if (drive.disabled) {
      drive.checked = false
      q.plasma_drive = false
    }
    let text = '仅线圈驱动使用 CS、PF 的电流历史。'
    if (off) text = '未扣壁响应。勾选扣壁后可选择是否加入等离子体驱动。'
    else if (supplied) text += '已提供逐时刻壁磁链。'
    else if (builtIn) text += '请确认本地 #23689 归档含 EFIT 壁磁链。'
    else if (stored)
      text +=
        ` 已备 ${stored.count} 帧 EFIT 磁链，${stored.start_ms} 至 ${stored.end_ms} ms。` +
        (covered ? '' : '当前时刻超出覆盖范围。')
    else if (allowed) text += '如需等离子体驱动，请先从该炮 EFIT 准备壁磁链。'
    else text += '当前来源未提供等离子体壁磁链。'
    if (drive.checked && !supplied) text += '引用 EFIT 后不宜作为独立验证。'
    note.textContent = text
    if (!prepare) return
    prepare.hidden = !allowed
    prepare.disabled = !!fluxJob.shot || !Number.isInteger(q.shot) || q.shot < 1
    prepare.textContent = stored ? '从 EFIT 更新磁链' : '从 EFIT 准备壁磁链'
    const status = byId('fluxStatus')
    status.innerHTML = fluxJob.shot
      ? progressText(fluxJob.frame)
      : fluxJob.failed === shot
        ? `<p class="warn">${esc(fluxJob.error)}</p>`
        : ''
  }
  fluxJob.paint = update
  if (prepare)
    prepare.onclick = async () => {
      const shot = String(q.shot)
      fluxJob.shot = shot
      fluxJob.failed = null
      fluxJob.frame = { message: '正在查找 EFIT 文件…' }
      update()
      try {
        const response = await runDesign(
          { task: 'wall_flux', machine, params: { shot: q.shot } },
          (frame) => {
            fluxJob.frame = frame
            fluxJob.paint()
          },
        )
        if (response.error) throw Error(response.error)
        setup.preparedFlux[shot] = response.result
        if (drive.isConnected && q.plasma_drive) onChange()
      } catch (e) {
        fluxJob.failed = shot
        fluxJob.error = e.message
      } finally {
        fluxJob.shot = null
        fluxJob.paint()
      }
    }
  update()
  return update
}
