// 连续量只在浏览时缩短为两位有效数字。模型和导出保留原值，编辑时可直接核对完整数值。
// 炮号、网格点数等标识与计数不参与舍入。时间按毫秒显示，避免参考线与输入时刻错位。
function compact(x) {
  return String(Number(x.toPrecision(2)))
}

// 固定边界的电流读数统一显示一位小数，消除微小负数舍入后的 “-0.0”。
export function currentKA(value) {
  if (!Number.isFinite(value)) return '—'
  const text = value.toFixed(1)
  return text === '-0.0' ? '0.0' : text
}

export function numericValue(value, current = false) {
  if (!Number.isFinite(value)) return 'value=""'
  const text = current ? currentKA(value) : compact(value)
  return `value="${text}" data-exact="${value}" title="${value}"${current ? ' data-current-ka' : ''}`
}

export function setNumericValue(box, value) {
  box.dataset.exact = box.title = String(value)
  box.value = box.hasAttribute('data-current-ka') ? currentKA(value) : compact(value)
}

// 控件由各面板动态生成。仅处理显式声明 data-exact 的数值框。
export function enableNumericEditing() {
  document.addEventListener('focusin', ({ target }) => {
    if (target.matches('input[data-exact]')) {
      target.value = target.dataset.exact
      target.select()
    }
  })
  document.addEventListener(
    'input',
    ({ target }) => {
      if (target.matches('input[data-exact]')) target.dataset.exact = target.title = target.value
    },
    true,
  )
  document.addEventListener('focusout', ({ target }) => {
    if (target.matches('input[data-exact]') && Number.isFinite(target.valueAsNumber) && target.validity.valid)
      setNumericValue(target, target.valueAsNumber)
  })
}
