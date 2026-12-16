import { numericValue } from './numbers.js'
// 参数信息页。示例 parameterViews(setup, download, useShot)。
// 采集通道名允许编辑，id 始终对应装置测点名，避免 Flux001 与 flux1 错位。
import { esc } from './plot.js'

const $ = (id) => document.getElementById(id)
const fields = ['channel', 'unit', 'RC', 'k']
const xlsxType = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
function warning(row) {
  if (row.RC <= 0) return 'RC 非正'
  if (row.RC === row.k) return 'RC 与 k 相同'
  return ''
}

export function parameterViews({ diagnostics, calibrationShots }, download, useShot) {
  const host = $('information')
  const original = diagnostics.rows
  const key = 'exl50u-coeff-' + diagnostics.revision
  // 仅存发生变化的行。原工作簿更新后会使用新的版本键。
  let saved = JSON.parse(localStorage.getItem(key) || '{}')
  let draft = null,
    imported = '',
    onlyChanges = false,
    busy = false,
    group = 'MPT',
    search = '',
    flagged = false,
    mode = 'geometry'
  // 旧版本保存的行可能没有数据库通道。固定列始终取当前测点表。
  const current = (row) => {
    const item = { ...row }
    if (saved[row.id]) for (const key of fields) item[key] = saved[row.id][key]
    return item
  }
  const active = (row) => draft?.[row.id] || current(row)
  const edited = (row) => fields.some((field) => active(row)[field] !== row[field])
  const pending = (row) => fields.some((field) => draft[row.id][field] !== current(row)[field])
  const groups = [
    ['MPT', '极向磁探针'],
    ['MPN', '法向磁探针'],
    ['FLUX', '磁通环'],
  ]
  function cell(row, field) {
    const value = active(row)[field]
    const before = imported ? current(row)[field] : row[field]
    const changed = value !== before
    const title = changed ? (imported ? '保存前 ' : 'Excel 原值 ') + before : String(value)
    const display = typeof value === 'number' ? Number(value.toPrecision(10)) : value
    const label = `aria-label="${esc(row.id)} ${field}" data-field="${field}"`
    let body = esc(display)
    if (draft) {
      if (field === 'unit') {
        const units = row.group === 'FLUX' ? ['Web_V', 'Wb_V', 'mWb_V'] : ['T_V', 'mT_V', 'G_V']
        body = `<select ${label}>${units.map((u) => `<option ${value === u ? 'selected' : ''}>${u}</option>`).join('')}</select>`
      } else {
        const type =
          field === 'channel' ? 'type="text" pattern="[A-Za-z][A-Za-z0-9_]*"' : 'type="number" step="any"'
        const attrs = field === 'channel' ? `value="${esc(value)}"` : numericValue(value)
        body = `<input ${label} ${type} ${attrs} required>`
      }
      if (imported && changed) body += `<small class="before-value">原值 ${esc(before)}</small>`
    }
    return `<td title="${esc(title)}" class="${changed ? 'changed' : ''}">${body}</td>`
  }

  function rows() {
    const match = search.trim().toUpperCase()
    const items = original.filter(
      (row) =>
        row.group === group &&
        (!onlyChanges || pending(row)) &&
        (!flagged || warning(active(row))) &&
        [row.id, row.channel, active(row).channel, row.database].some((s) =>
          s.toUpperCase().includes(match),
        ),
    )
    $('rowCount').textContent = items.length + ' 路'
    $('diagRows').innerHTML =
      items
        .map((row) => {
          return `<tr data-id="${esc(row.id)}">${fields.map((f) => cell(row, f)).join('')}
        <td class="result-channel" title="${esc(row.database_unit)}">${esc(row.database)}</td>
        <td><button type="button" class="link" ${draft ? 'data-revert' : 'data-sensor'}>${draft ? '还原本行' : '查看涡流'}</button></td></tr>`
        })
        .join('') || '<tr><td colspan="6">没有匹配的通道</td></tr>'
  }

  function workbookNote(text, failed = false) {
    const note = host.querySelector('.edit-note')
    if (!note || mode !== 'diagnostics') return
    note.textContent = text
    note.classList.toggle('workbook-error', failed)
  }

  // 下载整张表，包含浏览器里已保存的修改。搜索、筛选和当前显示的分组不影响导出范围。
  async function exchangeWorkbook(file) {
    busy = true
    const action = file ? 'import' : 'export'
    for (const el of host.querySelectorAll('.workbook-tools button, #editTable')) el.disabled = true
    workbookNote(file ? '正在核对三张工作表…' : '正在生成 Excel…')
    try {
      const response = await fetch('/api/v1/diagnostics/' + action, {
        method: 'POST',
        headers: { 'Content-Type': file ? xlsxType : 'application/json' },
        body: file || JSON.stringify({ rows: original.map(current) }),
      })
      if (!response.ok) throw Error((await response.json()).error || '请检查工作簿格式')
      if (file) {
        const { rows } = await response.json()
        // 待保存数据与现用参数分开，取消时完整保留已保存的版本。
        draft = Object.fromEntries(rows.map((row) => [row.id, row]))
        const first = original.find(pending)
        if (!first) {
          draft = null
          workbookNote(`已核对 ${rows.length} 路，文件与当前参数一致。`)
          return
        }
        imported = file.name
        group = first.group
        search = ''
        flagged = false
        onlyChanges = true
        if (mode === 'diagnostics') showDiagnostics()
      } else {
        const url = URL.createObjectURL(await response.blob())
        const a = document.createElement('a')
        a.href = url
        a.download = 'EXL-50U-diagnostics.xlsx'
        a.click()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
        workbookNote(`已导出 ${original.length} 路。离线修改前四列后，可导入同一份工作簿。`)
      }
    } catch (error) {
      workbookNote((file ? '导入失败，现有参数已保留。' : '导出失败。') + error.message, true)
    } finally {
      busy = false
      for (const el of host.querySelectorAll('.workbook-tools button, #editTable')) el.disabled = !!draft
    }
  }

  function previewNote() {
    if (!imported) return
    const changes = original.filter(pending)
    const counts = groups.map(([id]) => `${id} ${changes.filter((r) => r.group === id).length} 路`)
    workbookNote(`预览 ${imported} · ${counts.join('，')}。点击“保存修改”后，三组参数一起生效。`)
  }

  function showDiagnostics() {
    const edits = Object.keys(saved).length
    const total = original.filter((r) => warning(active(r))).length
    host.innerHTML = `<div class="info-side"><h2>诊断参数</h2>
      ${groups.map(([id, label]) => `<button data-group-id="${id}" aria-pressed="${group === id}"><b>${id}</b> ${label}<span>${original.filter((r) => r.group === id).length}</span></button>`).join('')}
      <div class="workbook-tools">
        <button type="button" id="exportExcel">导出 Excel ↓</button>
        <button type="button" id="importExcel">导入 Excel ↑</button>
        <input type="file" id="excelFile" accept=".xlsx" hidden>
        <button type="button" class="export-table">导出 JSON ↓</button>
      </div>
      <div class="info-note"><h3>标定表</h3><p>${esc(diagnostics.source)}<br>${original.length} 路 · 本地修改 ${edits} 路</p>
      <p>Excel 含全部三组。可修改原始电压通道、unit、RC 和 k。请保留数据库通道和测点 ID。</p>
      <p>原始电压使用 unit 和 k 换算。数据库通道已扣除 TF，直接读取 T 或 Wb。</p>
      <p>${esc(diagnostics.channelSource)}</p>
      <p>${total} 路 RC 非正或与 k 相同，保留原表数值，请核对。</p></div>
      </div>
      <div class="info-body"><div class="info-tools">
        <h2>${group} <small id="rowCount"></small></h2>
        <input type="search" aria-label="搜索通道" placeholder="搜索通道名" value="${esc(search)}">
        <label><input type="checkbox" id="flagged" ${flagged ? 'checked' : ''}>仅看待核对</label>
        ${imported ? `<label><input type="checkbox" id="pendingOnly" ${onlyChanges ? 'checked' : ''}>仅看变更</label>` : ''}
        ${draft ? '<button id="discard">取消</button><button id="saveTable" class="primary">保存修改</button>' : '<button id="editTable" class="primary">编辑参数</button>'}
      </div>
      <p class="edit-note" role="status">${draft ? '编辑中 · 修改仅保存在当前浏览器，原 Excel 保持不变。' : '悬停查看完整数值，修改项可对照 Excel 原值。'}</p>
      <div class="info-scroll"><table class="info-table"><thead><tr><th>原始电压通道</th><th>unit</th><th>${group === 'FLUX' ? 'RC（原表）' : 'RC / ms'}</th><th>系数 k</th><th>数据库通道</th><th>操作</th></tr></thead><tbody id="diagRows"></tbody></table></div></div>`
    rows()
    previewNote()
    for (const btn of host.querySelectorAll('[data-group-id]'))
      btn.onclick = () => {
        group = btn.dataset.groupId
        search = ''
        flagged = false
        showDiagnostics()
      }
    host.querySelector('[type=search]').oninput = (e) => {
      search = e.target.value
      rows()
    }
    $('flagged').onchange = (e) => {
      flagged = e.target.checked
      rows()
    }
    host.querySelector('.export-table').onclick = () =>
      download('EXL-50U-diagnostics', { ...diagnostics, rows: original.map(current) })
    for (const el of host.querySelectorAll('.workbook-tools button, #editTable'))
      el.disabled = busy || !!draft
    $('exportExcel').onclick = () => exchangeWorkbook()
    $('importExcel').onclick = () => $('excelFile').click()
    $('excelFile').onchange = (e) => {
      const file = e.target.files[0]
      e.target.value = ''
      if (file) exchangeWorkbook(file)
    }
    if (imported)
      $('pendingOnly').onchange = (e) => {
        onlyChanges = e.target.checked
        rows()
      }
    if (!draft)
      $('editTable').onclick = () => {
        draft = Object.fromEntries(original.map((r) => [r.id, current(r)]))
        showDiagnostics()
      }
    if (draft) {
      $('discard').onclick = () => {
        draft = null
        imported = ''
        onlyChanges = false
        showDiagnostics()
      }
      $('saveTable').onclick = saveTable
      $('diagRows').oninput = (e) => {
        const el = e.target,
          id = el.closest('tr').dataset.id,
          field = el.dataset.field
        draft[id][field] =
          el.type === 'number' ? (el.value === '' ? '' : el.valueAsNumber) : el.value.trim()
        const row = original.find((r) => r.id === id)
        const before = imported ? current(row)[field] : row[field]
        el.closest('td').classList.toggle('changed', before !== draft[id][field])
        previewNote()
      }
    }
    $('diagRows').onclick = (e) => {
      const btn = e.target.closest('button')
      if (!btn) return
      const id = btn.closest('tr').dataset.id
      if (draft) {
        const row = original.find((r) => r.id === id)
        draft[id] = imported ? current(row) : { ...row }
        rows()
        previewNote()
      } else useShot(null, id)
    }
  }
  function saveTable() {
    const changes = {},
      seen = new Set()
    for (const row of original) {
      const v = draft[row.id]
      if (
        !/^[A-Za-z][A-Za-z0-9_]*$/.test(v.channel) ||
        seen.has(v.channel.toLowerCase()) ||
        !Number.isFinite(v.RC) ||
        !Number.isFinite(v.k)
      ) {
        group = row.group
        search = row.id
        flagged = false
        onlyChanges = false
        showDiagnostics()
        workbookNote(row.id + ' 请检查采集通道是否重名、RC 和 k 是否已填写。', true)
        return
      }
      seen.add(v.channel.toLowerCase())
      if (edited(row)) changes[row.id] = v
    }
    localStorage.setItem(key, JSON.stringify(changes))
    saved = changes
    draft = null
    imported = ''
    onlyChanges = false
    showDiagnostics()
    workbookNote('已保存至当前浏览器。下次选择“原始电压计算”时生效。')
  }

  function showShots() {
    const single = calibrationShots.rows.filter((r) => r.coils.length === 1)
    host.innerHTML = `<div class="info-side"><h2>标定炮信息</h2>
      <div class="info-note"><h3>${esc(calibrationShots.date)}</h3><p>${esc(calibrationShots.description)}</p>
      <p>单线圈 ${single.length} 炮，其他 ${calibrationShots.rows.length - single.length} 炮。</p>
      <p>选择“带入涡流”后核对测量通道和时间范围，点击“计算涡流”取数。</p>
      <p>当前二维模型由 CS 和 PF 驱动。TF 标定炮只列记录。</p></div>
      <button class="export-table">导出标定记录 ↓</button></div>
      <div class="info-body"><div class="info-tools"><h2>电磁诊断标定炮</h2>
      <select aria-label="标定炮类别"><option>全部记录</option><option>单线圈</option><option>其他</option></select></div>
      <div class="info-scroll"><table class="info-table"><thead><tr><th>炮号</th><th>通电线圈</th><th>电流 / kA</th><th>说明</th><th>操作</th></tr></thead><tbody>
      ${calibrationShots.rows
        .map(({ shot, coils, current_kA, note }) => {
          const available = coils.length && coils.every((n) => n === 'CS' || n.startsWith('PF'))
          return `<tr data-single="${coils.length === 1}"><td>#${shot}</td><td>${esc(coils.join('、') || '—')}</td><td>${esc(current_kA || '—')}</td>
          <td>${esc(note || (coils.length === 1 ? '单独通电' : '联合通电'))}</td>
          <td>${available ? `<button class="link" data-shot="${shot}">带入涡流 →</button>` : '—'}</td></tr>`
        })
        .join('')}</tbody></table></div></div>`
    host.querySelector('.export-table').onclick = () =>
      download('EXL-50U-calibration-shots', calibrationShots)
    host.querySelector('select').onchange = (e) => {
      const idx = e.target.selectedIndex
      for (const tr of host.querySelectorAll('tbody tr'))
        tr.hidden = idx !== 0 && tr.dataset.single !== String(idx === 1)
    }
    for (const btn of host.querySelectorAll('[data-shot]'))
      btn.onclick = () => useShot(Number(btn.dataset.shot))
  }

  function show(page) {
    mode = page
    if (page) history.replaceState(null, '', page === 'geometry' ? '#mesh' : '#' + page)
    $('infoTabs').hidden = !page
    const table = page && page !== 'geometry'
    host.hidden = !table
    document.querySelector('main').hidden = !!table
    $('download').hidden = !!table
    $('settings').hidden = !!table
    $('status').hidden = !!table
    for (const tab of $('infoTabs').querySelectorAll('button'))
      tab.setAttribute('aria-pressed', tab.dataset.info === page)
    if (page === 'diagnostics') showDiagnostics()
    if (page === 'shots') showShots()
  }
  $('infoTabs').onclick = (e) => {
    const page = e.target.dataset.info
    if (page && page !== mode) show(page)
  }
  return { show, overrides: () => (Object.keys(saved).length ? saved : null) }
}
